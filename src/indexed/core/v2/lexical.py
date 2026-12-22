"""BM25 lexical retrieval and rank fusion for v2's hybrid ranking (#205).

No LlamaIndex/torch import (numpy only, function-local): unit-testable without
the ML stack and safe on the <1 s CLI startup path.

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
than a statistical side effect. Unquoted identifiers and rare-word coverage,
the other signals that may move a hit across the floor, live in ``evidence.py``.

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
from functools import lru_cache
from typing import (
    TYPE_CHECKING,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

if TYPE_CHECKING:
    import numpy as np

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
#: question — a token the user quoted, a literal (version) the query names, or an
#: unquoted identifier. One constant because all are the same signal: the text
#: contains the thing that was asked about. The weakest identifier-keyed answer on the corpus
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


#: A character that continues a word. Thai, Lao, Burmese, Khmer, Japanese, Chinese
#: and Korean are left out: they put no space next to an identifier.
_WORD_CHARACTER = (
    r"[^\W\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff"
    r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]"
)


@lru_cache(maxsize=128)
def whole_word(token: str, pattern: Optional[str] = None) -> "re.Pattern[str]":
    """``token``, or ``pattern`` standing for it, not continued by a longer word.

    An edge is checked only where the token itself has a word character there, so
    ``--flag``, ``.env`` and ``foo()`` still match beside one.
    """
    before = rf"(?<!{_WORD_CHARACTER})" if re.match(_WORD_CHARACTER, token) else ""
    after = rf"(?!{_WORD_CHARACTER})" if re.match(_WORD_CHARACTER, token[-1]) else ""
    body = re.escape(token) if pattern is None else pattern
    return re.compile(before + body + after, re.IGNORECASE)


def identifier_present(text: str, identifiers: Sequence[str]) -> bool:
    """True when ``text`` has any quoted identifier as a whole word, in any case."""
    if not identifiers:
        return False
    haystack = text.lower()
    for identifier in identifiers:
        # Finding the substring first is far cheaper than scanning with the pattern.
        found = haystack.find(identifier)
        if found >= 0 and whole_word(identifier).search(haystack, max(found - 1, 0)):
            return True
    return False


class LexicalShard:
    """One collection's term statistics, independent of the scope it is asked in.

    Everything BM25 needs that does not depend on the other collections, so it
    can be kept between searches while the scope-wide IDF and average length are
    still computed over exactly the collections a search names.
    """

    def __init__(self, texts: Mapping[str, str]) -> None:
        import numpy as np

        self.ids: List[str] = sorted(texts)
        lengths: List[int] = []
        rows: Dict[str, List[int]] = {}
        counts: Dict[str, List[int]] = {}
        for row, node_id in enumerate(self.ids):
            tokens = tokenize(texts[node_id])
            lengths.append(len(tokens))
            for term, count in Counter(tokens).items():
                rows.setdefault(term, []).append(row)
                counts.setdefault(term, []).append(count)
        self.lengths = np.array(lengths, dtype=np.float64)
        self._postings = {
            term: (
                np.array(rows[term], dtype=np.int32),
                np.array(counts[term], dtype=np.int32),
            )
            for term in rows
        }
        self._stems: Optional[Dict[str, List[str]]] = None

    def __len__(self) -> int:
        return len(self.ids)

    def rows_of_stem(self, wanted: str) -> "np.ndarray":
        """The rows whose text contains any word with the stem ``wanted``."""
        import numpy as np

        if self._stems is None:
            from indexed.core.v2.evidence import stem

            stems: Dict[str, List[str]] = {}
            for term in self._postings:
                stems.setdefault(stem(term), []).append(term)
            self._stems = stems
        found = [self._postings[term][0] for term in self._stems.get(wanted, ())]
        if not found:
            return np.empty(0, dtype=np.int32)
        return found[0] if len(found) == 1 else np.unique(np.concatenate(found))

    def postings(self, term: str) -> "Optional[Tuple[np.ndarray, np.ndarray]]":
        """``(rows, counts)`` of the chunks containing ``term``, or ``None``."""
        return self._postings.get(term)

    def containing(self, term: str) -> List[str]:
        """The node ids whose text contains ``term`` as a whole token."""
        found = self._postings.get(term)
        return [] if found is None else [self.ids[row] for row in found[0].tolist()]


class Bm25Index:
    """Okapi BM25 over one scope's chunk texts.

    Built from ``{key: text}``, or from per-collection shards. The corpus is the
    *scope's* chunks — every collection a search was asked for, pooled into one
    index — because the point of hybrid ranking is one cross-source order, not
    one per source.
    """

    def __init__(self, documents: Mapping[Key, str]) -> None:
        texts: Dict[str, Dict[str, str]] = {}
        for (collection, node_id), text in documents.items():
            texts.setdefault(collection, {})[node_id] = text
        self._use({name: LexicalShard(chunks) for name, chunks in texts.items()})

    @classmethod
    def over(cls, shards: Mapping[str, LexicalShard]) -> "Bm25Index":
        """The index over already-built collection shards, keyed by collection."""
        index = cls.__new__(cls)
        index._use(shards)
        return index

    def _use(self, shards: Mapping[str, LexicalShard]) -> None:
        # Keys are visited in canonical order, so two processes that see the same
        # chunks in a different discovery order score and tie-break identically —
        # the same query must produce the same order through the CLI and the MCP
        # server (#205 parity).
        self._shards = sorted(shards.items())
        self._total = sum(len(shard) for _, shard in self._shards)
        length = sum(float(shard.lengths.sum()) for _, shard in self._shards)
        self._average_length = (length / self._total if self._total else 0.0) or 1.0

    def __len__(self) -> int:
        return self._total

    def idf(self, term: str) -> float:
        """How rare ``term`` is in the scope; highest for a term it never contains."""
        frequency = sum(
            len(found[0])
            for _, shard in self._shards
            if (found := shard.postings(term)) is not None
        )
        return math.log((self._total - frequency + 0.5) / (frequency + 0.5) + 1.0)

    def scores(self, query: str) -> Dict[Key, float]:
        """BM25 score for every chunk that shares at least one query token."""
        import numpy as np

        terms = Counter(tokenize(query))
        idf = {term: self.idf(term) for term in terms}
        out: Dict[Key, float] = {}
        for name, shard in self._shards:
            totals = np.zeros(len(shard))
            norm = BM25_K1 * (
                1 - BM25_B + BM25_B * shard.lengths / self._average_length
            )
            for term, repeats in terms.items():
                found = shard.postings(term)
                if found is None:
                    continue
                rows, counts = found
                totals[rows] += (
                    repeats * idf[term] * counts * (BM25_K1 + 1) / (counts + norm[rows])
                )
            for row in np.flatnonzero(totals).tolist():
                out[(name, shard.ids[row])] = float(totals[row])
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
    cosine: float,
    rrf: float,
    *,
    identifier: bool,
    literal_share: float = 0.0,
    coverage: float = 0.0,
) -> float:
    """The one cross-source relevance a hybrid hit reports.

    Cosine (the absolute, model-bounded signal the floor judges) plus a bounded
    lexical re-order term plus verbatim evidence. ``identifier`` says whether the
    chunk contains a token the query quoted; ``literal_share`` is how strongly
    its DOCUMENT carries a literal the query names — ``count / top`` over the
    scope, so a document that names the literal in every chunk earns the full
    ``IDENTIFIER_BONUS`` and one that names it nowhere earns nothing.

    Both are the SAME signal (the text contains something the question named),
    so they share ONE bounded lift: the stronger of the two sets the multiple of
    ``IDENTIFIER_BONUS``, never their sum. Stacking them would hand a hit 0.30 of
    verbatim lift where the floor margin (0.060) was measured against 0.15, and
    a fused score near the floor could then turn an abstention into an answer
    the evidence does not support. A negative share (a question that is only an
    identifier nothing in the scope carries) lowers the hit by the same bound.

    ``coverage`` is the already-bounded lift for the question's rare words.
    """
    relevance = cosine + LEXICAL_TIE_BREAK * rrf_share(rrf)
    evidence = min(max(literal_share, -1.0), 1.0)
    if identifier:
        evidence = 1.0
    return relevance + IDENTIFIER_BONUS * evidence + coverage


__all__ = [
    "BM25_B",
    "BM25_K1",
    "IDENTIFIER_BONUS",
    "LEXICAL_TIE_BREAK",
    "RRF_K",
    "Bm25Index",
    "Key",
    "LexicalShard",
    "fused_relevance",
    "identifier_present",
    "literal_terms",
    "quoted_identifiers",
    "reciprocal_rank_fusion",
    "rrf_share",
    "tokenize",
    "whole_word",
]
