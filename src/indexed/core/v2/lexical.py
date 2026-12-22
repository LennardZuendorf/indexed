"""BM25 lexical retrieval and rank fusion for v2's hybrid ranking (#205).

Pure Python, no LlamaIndex/torch import: unit-testable without the ML stack and
safe on the <1 s CLI startup path.

**Why BM25.** The dense retriever's weakness on a mixed corpus is not ranking
(it finds the answer's document first in every M2 slice) but confidence on
verbatim identifiers: a code chunk that literally contains ``DEFAULT_BATCH_SIZE``
can sit below the cosine floor while a prose page about the same words sits
above it. BM25 is the cheapest retriever that rewards an exact rare term, and it
needs nothing but the chunk text the docstore already stores.

**Why reciprocal-rank fusion, and why its weight is bounded.** Fusion has to
stay honest about what a rank means. A rank-based score (RRF, min-max, z-score)
is query-relative: the best candidate always scores ~1.0, so a rank-only score
can never clear — or fail to clear — an absolute abstention floor. The M2
measurement is blunt about the consequence: with a pure RRF score the five
unanswerable probes score as high as the answerable ones. So the fused score
stays on the cosine scale and the lexical list enters as a bounded re-order
term, ``LEXICAL_TIE_BREAK`` — a tie-break worth less than the margin by which
the closest negative probe already sits below the floor (0.026 on this corpus,
see docs/spec/eval/m2-ranking.md). That keeps one comparable score across
sources while letting the lexical order decide near-ties.

**Why a verbatim-identifier bonus.** Across the golden set every identifier
question quotes its identifier in backticks and no unanswerable probe quotes
anything, while lexical overlap alone cannot tell "mentions Postgres" from
"answers about Postgres" (lesson: 2026-11-30). Quoted-token presence is
therefore the one lexical signal that is *evidence about the question* rather
than a statistical side effect, and it is the only signal allowed to lift a
document over the floor.

**Why dotted numerics are compound tokens.** A version (``v0.3.2``) is an
*identity* token: it carries no meaning to a bag of words or to a dense vector,
it only names one release. Splitting it into ``v0 3 2`` leaves three tokens that
every page in a release history contains, which destroys the single term that
tells eight near-duplicate release-notes pages apart. ``tokenize`` therefore
emits each dotted-numeric run as one extra token ALONGSIDE the split ones, on
both sides, so the term is rare exactly where it is discriminating (lesson:
2026-12-16).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Dict, Iterable, List, Mapping, Sequence, Tuple

#: One candidate, identified by its collection and the docstore node id.
Key = Tuple[str, str]

#: Reciprocal-rank-fusion damping. 60 is the value from the original RRF paper
#: and is deliberately not tuned here: with a bounded weight the ordering it
#: produces is what matters, not its absolute scale.
RRF_K = 60

#: How much a document ranked best by BOTH retrievers may gain over its cosine.
#: Measured ceiling: the closest unanswerable probe puts its best document
#: 0.026 below the 0.60 *M2 harness* floor, so any larger weight turns that
#: probe into a leak. See ``docs/spec/eval/m2-ranking.md`` §"Why the two
#: constants are bounds". The shipped product floor is a different, lower number
#: measured on a real corpus (``docs/spec/eval/abstention-floor-2026-12-02.md``);
#: this bound is the harness's, and the harness applies it explicitly.
LEXICAL_TIE_BREAK = 0.02

#: Absolute relevance credited to a chunk that carries verbatim evidence for the
#: question — a token the user quoted, or a literal (version) the query names.
#: One constant for both because both are the same signal: the text contains the
#: thing that was asked about. The weakest identifier-keyed answer on the corpus
#: sits at cosine 0.510, so evidence must be worth >= 0.090 to clear the
#: harness's 0.60 floor; 0.15 leaves that case a margin (0.060) wider than the
#: closest negative probe's (0.026). The lift is bounded here, not per hit: a
#: document earns at most this much, whatever the query quotes or names.
IDENTIFIER_BONUS = 0.15

#: Okapi BM25 parameters. Fixed at the textbook defaults; the corpus is 24
#: documents, far too small to justify fitting k1/b.
BM25_K1 = 1.2
BM25_B = 0.75

#: A backticked run in the query, e.g. ``sync.batch_size`` in
#: "`sync.batch_size` missing from the config fails startup".
_QUOTED = re.compile(r"`([^`]+)`")

#: Word characters only: identifiers split into their parts, so a query token
#: and a chunk token meet on the same terms whether written in camelCase, with
#: underscores, or with dashes.
_TOKEN = re.compile(r"[a-z0-9]+")

#: A dotted-numeric run — ``0.3.2`` inside ``v0.3.2``. Emitted as ONE extra
#: compound token beside the split ones (see the module docstring): a date like
#: ``2026-12-16`` has no dots and produces none.
_DOTTED = re.compile(r"\d+(?:\.\d+)+")


def tokenize(text: str) -> List[str]:
    """Lowercased alphanumeric tokens plus dotted-numeric runs — ONE tokenization.

    Both sides of a search use this, so ``indexed v0.3.2 release notes`` yields
    ``[..., "v0", "3", "2", "0.3.2"]`` on both a query and a chunk it matches.
    """
    lowered = text.lower()
    return _TOKEN.findall(lowered) + _DOTTED.findall(lowered)


def literal_terms(query: str) -> Tuple[str, ...]:
    """The query's dotted-numeric literals, lowercased, in first-appearance order.

    A version names an identity, not a meaning, so a match on it is *evidence*
    about which document was asked for rather than a statistical coincidence
    (``quoted_identifiers`` for the same reason, on backticked tokens).
    """
    seen: Dict[str, None] = {}
    for match in _DOTTED.finditer(query.lower()):
        seen.setdefault(match.group(0), None)
    return tuple(seen)


def quoted_identifiers(query: str) -> Tuple[str, ...]:
    """Lowercased backticked tokens of a query, in order, without duplicates."""
    seen: Dict[str, None] = {}
    for match in _QUOTED.finditer(query):
        token = match.group(1).strip().lower()
        if token:
            seen.setdefault(token, None)
    return tuple(seen)


def identifier_present(text: str, identifiers: Sequence[str]) -> bool:
    """True when ``text`` contains any quoted identifier verbatim (case-insensitive)."""
    if not identifiers:
        return False
    haystack = text.lower()
    return any(identifier in haystack for identifier in identifiers)


class Bm25Index:
    """An in-memory Okapi BM25 index over one scope's chunk texts.

    Built from ``{key: text}``. The corpus is the *scope's* chunks — every
    collection a search was asked for, pooled into one index — because the
    point of hybrid ranking is one cross-source order, not one per source.
    """

    def __init__(self, documents: Mapping[Key, str]) -> None:
        # Keys are visited in canonical order, so two processes that see the same
        # chunks in a different discovery order score and tie-break identically —
        # the same query must produce the same order through the CLI and the MCP
        # server (#205 parity).
        self._keys: List[Key] = sorted(documents)
        self._tokens: List[Counter[str]] = []
        self._lengths: List[int] = []
        document_frequency: Counter[str] = Counter()
        for key in self._keys:
            tokens = tokenize(documents[key])
            counts = Counter(tokens)
            self._tokens.append(counts)
            self._lengths.append(len(tokens))
            document_frequency.update(counts.keys())
        total = len(self._keys)
        self._average_length = (sum(self._lengths) / total if total else 0.0) or 1.0
        self._idf = {
            term: math.log((total - frequency + 0.5) / (frequency + 0.5) + 1.0)
            for term, frequency in document_frequency.items()
        }

    def __len__(self) -> int:
        return len(self._keys)

    def scores(self, query: str) -> Dict[Key, float]:
        """BM25 score for every chunk that shares at least one query token."""
        terms = tokenize(query)
        if not terms:
            return {}
        out: Dict[Key, float] = {}
        for key, counts, length in zip(self._keys, self._tokens, self._lengths):
            total = 0.0
            for term in terms:
                frequency = counts.get(term)
                if not frequency:
                    continue
                total += (
                    self._idf[term]
                    * frequency
                    * (BM25_K1 + 1)
                    / (
                        frequency
                        + BM25_K1
                        * (1 - BM25_B + BM25_B * length / self._average_length)
                    )
                )
            if total > 0.0:
                out[key] = total
        return out

    def top(self, query: str, limit: int) -> List[Tuple[Key, float]]:
        """The ``limit`` best-scoring chunks, best first; ties broken by key."""
        scored = self.scores(query)
        ordered = sorted(scored.items(), key=lambda item: (-item[1], item[0]))
        return ordered[: max(limit, 0)]


def reciprocal_rank_fusion(
    rankings: Iterable[Sequence[Key]], *, k: int = RRF_K
) -> Dict[Key, float]:
    """RRF over any number of ranked key lists: ``sum(1 / (k + rank))``.

    A key's rank is its 1-based position in each list it appears in; a key that
    one retriever never returned simply does not contribute from it.
    """
    fused: Dict[Key, float] = {}
    for ranking in rankings:
        for position, key in enumerate(ranking, start=1):
            fused[key] = fused.get(key, 0.0) + 1.0 / (k + position)
    return fused


def rrf_share(score: float, *, k: int = RRF_K) -> float:
    """An RRF score as a share of the best score a two-retriever agreement can reach."""
    best = 2.0 / (k + 1)
    return min(score / best, 1.0) if best else 0.0


def fused_relevance(
    cosine: float, rrf: float, *, identifier: bool, literal_share: float = 0.0
) -> float:
    """The one cross-source relevance a hybrid hit reports.

    Cosine (the absolute, model-bounded signal the floor judges) plus a bounded
    lexical re-order term plus verbatim evidence. ``identifier`` says whether the
    chunk carries verified typed evidence or a quoted identifier; ``literal_share`` is how strongly
    its DOCUMENT carries a literal the query names — ``count / top`` over the
    scope, so a document that names the literal in every chunk earns the full
    ``IDENTIFIER_BONUS`` and one that names it nowhere earns nothing.

    Both are the SAME signal (the text contains something the question named),
    so they share ONE bounded lift: the stronger of the two sets the multiple of
    ``IDENTIFIER_BONUS``, never their sum. Stacking them would hand a hit 0.30 of
    verbatim lift where the floor margin (0.060) was measured against 0.15, and
    a fused score near the floor could then turn an abstention into an answer
    the evidence does not support.
    """
    relevance = cosine + LEXICAL_TIE_BREAK * rrf_share(rrf)
    evidence = min(max(literal_share, 0.0), 1.0)
    if identifier:
        evidence = 1.0
    relevance += IDENTIFIER_BONUS * evidence
    return relevance


__all__ = [
    "BM25_B",
    "BM25_K1",
    "IDENTIFIER_BONUS",
    "LEXICAL_TIE_BREAK",
    "RRF_K",
    "Bm25Index",
    "Key",
    "fused_relevance",
    "identifier_present",
    "literal_terms",
    "quoted_identifiers",
    "reciprocal_rank_fusion",
    "rrf_share",
    "tokenize",
]
