"""What a question names and covers, judged against one scope's chunks.

The embedder cannot see two things a reader notices at once: that a hit carries
the very identifier the question asks about (``OPS-152``, ``MAX_OVERBOOKING``),
and that it uses none of the question's rare words. Both are absolute — a term
the scope never contains counts against every hit — so unlike a rank they can
move a hit across the abstention floor honestly.

Weights were chosen on the connector suite's dev split together with M2, the
version suite and ``eval/cases.json``; only the connector holdout split is held
out (docs/spec/eval/connector-suite-2026-12-22.md).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Set, Tuple

from indexed.core.v2.lexical import (
    Key,
    identifier_present,
    literal_terms,
    quoted_identifiers,
    tokenize,
    whole_word,
)

if TYPE_CHECKING:
    from indexed.core.v2.lexical import LexicalShard
    from indexed.core.v2.loaded import LoadedCollection

#: Relevance between covering none and all of a question's rare words.
COVERAGE_WEIGHT = 0.10

#: The covered share that neither lifts nor lowers a hit.
COVERAGE_NEUTRAL = 0.40

#: Cosine assumed for a verbatim hit on a question that is only an identifier:
#: the embedder has no meaning to compare there, so its ~0.1 is noise.
BARE_IDENTIFIER_COSINE = 0.45

#: What a mention is worth when the scope also holds the named document itself.
_MENTION_SHARE = 0.5

#: Longest token tested for an identifier shape, bounding the regex work.
_MAX_IDENTIFIER = 128

_QUOTED_RUN = re.compile(r"`[^`]*`")
_VERSION_RUN = re.compile(r"\bv?[0-9]+(?:\.[0-9]+)+\b", re.IGNORECASE)
_WORD = re.compile(r"[#\w][\w\-]*")

#: A command-line flag, ``--changed-since``. Read from the RAW query: ``_WORD``
#: starts at a word character, so it would hand ``-changed-since`` on and lose the
#: one part of the token that says it is a flag and not prose (#477).
_FLAG_RUN = re.compile(r"(?<![\w-])--[A-Za-z][\w-]*")

#: Shapes prose does not take: ``#356``, ``OPS-152``, snake_case, ``UN3480``.
#: ASCII by construction, like the words ``tokenize`` yields: ``\w`` would also
#: accept ``ф_１``, and a fullwidth digit is not an identifier's part.
_IDENTIFIER = re.compile(
    r"#[0-9]+"
    r"|[A-Za-z][A-Za-z0-9]*-[0-9]+"
    # One underscore is enough, including a LEADING one: a module-private
    # constant (``_RESPACEABLE``) is snake_case, and the previous form required
    # a letter or digit before the underscore, so it matched ``_A_B`` but not
    # ``_PRIVATE`` — the exact name people paste out of a traceback (#477).
    r"|\w*_\w+"
    r"|[A-Za-z]+[0-9]{2,}\w*",
    re.ASCII,
)

#: ``formatEta``, but also ``PostgreSQL``: worth matching verbatim, yet a word the
#: embedder knows, so it never makes a question bare.
_MIXED_CASE = re.compile(r"\w*[a-z][A-Z]\w*")

#: Tokens other people may space differently: ``ISO-27001``, ``iso 27001``. A lone
#: ``#356`` or a dotted path has no other spelling.
_RESPACEABLE = re.compile(r"[a-z0-9]+(?:[\s_-][a-z0-9]+)*", re.IGNORECASE | re.ASCII)

#: Words that only say what kind of thing an identifier is ("issue #356").
_IDENTIFIER_NOUNS = frozenset({"issue", "ticket", "pr", "error"})

#: English function words: frequent in questions, rare in reference text, so
#: their IDF alone would make "how do I" look like a rare term.
_STOPWORDS = frozenset(
    """a about after again all also am an and any are as at be because been before
    being between both but by can could did do does doesn don during each few for
    from get got had has have here how i if in into is it its just ll me more most
    my need no not now of off on once only or other our out over own re s same
    should so some such t than that the their them then there these they this to
    too under until up us very was we were what when where which while who whom
    whose why will with would you your""".split()
)

_SUFFIXES = (
    ("ies", "y"),
    ("sses", "ss"),
    ("ing", ""),
    ("ed", ""),
    ("es", ""),
    ("s", ""),
    ("ly", ""),
    ("e", ""),
)


def stem(word: str) -> str:
    """A light English stem, so "rotating" and "rotate" count as one word."""
    # Three letters still take y->i below, so "key" matches "keys".
    if len(word) <= 2 or any(char.isdigit() for char in word):
        return word
    for suffix, replacement in _SUFFIXES:
        if len(word) - len(suffix) >= 3 and word.endswith(suffix):
            if suffix == "s" and word.endswith("ss"):
                continue
            word = word[: len(word) - len(suffix)] + replacement
            break
    if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "ls":
        word = word[:-1]
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return word[:-1] + "i" if word.endswith("y") else word


@dataclass(frozen=True)
class Question:
    """The parts of a query that can be checked verbatim against a chunk."""

    quoted: Tuple[str, ...]
    literals: Tuple[str, ...]
    identifiers: Tuple[str, ...]
    terms: Tuple[str, ...]
    #: True when nothing but identifiers was asked.
    bare: bool

    @classmethod
    def parse(cls, query: str) -> "Question":
        quoted = quoted_identifiers(query)
        literals = literal_terms(query)
        # A flag is read off the raw query (``_WORD`` would drop its leading dash)
        # and removed from the prose like a quoted run: ``--changed-since`` names
        # a thing, so a question of only flags is a bare one (#477).
        flags = tuple(dict.fromkeys(_FLAG_RUN.findall(query)))
        prose = _FLAG_RUN.sub(" ", _VERSION_RUN.sub(" ", _QUOTED_RUN.sub(" ", query)))
        words = [word for word in _WORD.findall(prose) if len(word) <= _MAX_IDENTIFIER]
        unambiguous = {word for word in words if _IDENTIFIER.fullmatch(word)}
        identifiers = tuple(
            dict.fromkeys(
                list(flags)
                + [
                    word
                    for word in words
                    if word in unambiguous or _MIXED_CASE.fullmatch(word)
                ]
            )
        )
        rest: Set[str] = set()
        for word in _WORD.findall(prose):
            # Kept whole: tokenize drops other scripts, and unspaced CJK is a sentence.
            if not word.isascii():
                rest.add(word)
            elif word not in unambiguous:
                rest.update(tokenize(word))
        terms = dict.fromkeys(
            stem(token)
            for token in tokenize(query)
            if token not in _STOPWORDS and (len(token) > 1 or token.isdigit())
        )
        return cls(
            quoted=quoted,
            literals=literals,
            identifiers=identifiers,
            terms=tuple(terms),
            bare=bool(quoted or literals or identifiers)
            and not rest - _STOPWORDS - _IDENTIFIER_NOUNS,
        )


def document_key(node: Any) -> str:
    """The id a chunk is grouped under — ``source_id``, else its own node id.

    The same rule ``_group_by_document`` uses, so evidence is counted per the
    document a caller will actually see one row for.
    """
    return str((node.metadata or {}).get("source_id") or node.node_id)


def literal_share(
    collections: "Mapping[str, LoadedCollection]", literals: Tuple[str, ...]
) -> Dict[Tuple[str, str], float]:
    """How strongly each DOCUMENT carries a literal the query names, in ``[0, 1]``.

    A version is an identity token: ``v0.3.2`` names one release and nothing
    else, so a page that contains it verbatim is evidence about *which* document
    was asked for, not a statistical coincidence (lesson: 2026-12-16). The
    signal is deliberately DOCUMENT-scoped as well as scope-normalised:

    * per document, ``count`` = how many of its chunks contain the literal, and
      ``top`` = the maximum such count over the scope, so the best-evidenced
      document earns the full share and its rivals earn their ratio. A literal
      the scope does not contain makes ``top == 0`` and the signal completely
      inert.
    * every chunk of a document gets the SAME lift, so a document still ranks by
      its best chunk and the reported relevance stays monotone with the shown
      order (#451: a row must never display a score that contradicts its place).
    * several literals contribute their BEST share, not their sum: the lift is a
      fraction of one bounded ``IDENTIFIER_BONUS``, never a multiple of it.
    * a literal matches as a WHOLE dotted run, using the same ``tokenize`` the
      query went through: ``v0.3.20`` contains ``0.3.2`` as a substring but not
      as a token, and crediting it would vouch for a release the question never
      named — the one failure mode this signal exists to prevent.

    Reads the scope's postings, so it costs one lookup per literal.
    """
    best: Dict[Tuple[str, str], float] = {}
    for literal in literals:
        counts: Dict[Tuple[str, str], int] = {}
        for name, collection in collections.items():
            for node_id in collection.lexical.containing(literal):
                key = (name, document_key(collection.docs[node_id]))
                counts[key] = counts.get(key, 0) + 1
        top = max(counts.values(), default=0)
        for key, count in counts.items():
            best[key] = max(best.get(key, 0.0), count / top)
    return best


def _rarity(documents: int, total: int) -> float:
    """1.0 for an identifier only one document carries, falling as more do."""

    def idf(count: int) -> float:
        return math.log((total - count + 0.5) / (count + 0.5) + 1.0)

    return idf(documents) / idf(1) if documents > 1 else 1.0


def _names_document(identifier: str, document: str) -> bool:
    wanted, actual = identifier.lower(), document.lower()
    return actual == wanted or (wanted[0] == "#" and actual.endswith(wanted))


def _documents(
    collections: "Mapping[str, LoadedCollection]",
) -> Set[Tuple[str, str]]:
    return {
        (name, document_key(node))
        for name, collection in collections.items()
        for node in collection.docs.values()
    }


def identifier_share(
    collections: "Mapping[str, LoadedCollection]", identifiers: Tuple[str, ...]
) -> Dict[Tuple[str, str], float]:
    """How strongly each document carries an unquoted identifier, in ``[0, 1]``.

    The document an identifier *names* (ticket ``OPS-152``, issue ``#356``) earns
    the full share. One that mentions it earns its share of the most mentions,
    scaled by rarity: ``GitHub`` has an identifier's shape, but a word half the
    scope uses points at nothing.
    """
    best: Dict[Tuple[str, str], float] = {}
    if not identifiers:
        return best
    documents = _documents(collections)
    for identifier in identifiers:
        boundary = "" if identifier[0] == "#" else r"(?<![\w-])"
        verbatim = re.compile(
            rf"{boundary}{re.escape(identifier)}(?!\w)", re.IGNORECASE
        )
        parts = tokenize(identifier)
        if not parts:
            continue
        mentions: Counter[Tuple[str, str]] = Counter()
        for name, collection in collections.items():
            # Postings narrow the scan to chunks holding every part of the token.
            candidates = set.intersection(
                *(set(collection.lexical.containing(part)) for part in parts)
            )
            for node_id in candidates:
                node = collection.docs[node_id]
                if verbatim.search(node.get_content()):
                    mentions[(name, document_key(node))] += 1
        named = {key for key in documents if _names_document(identifier, key[1])}
        top = max(mentions.values(), default=0)
        weight = _rarity(len(mentions), len(documents)) * (
            _MENTION_SHARE if named else 1.0
        )
        for key, count in mentions.items():
            best[key] = max(best.get(key, 0.0), weight * count / top)
        for key in named:
            best[key] = 1.0
    return best


def _spelled_chunks(shard: "LexicalShard", parts: List[str]) -> Set[str]:
    """Chunks whose tokens can hold ``parts`` in order, however they are joined."""
    # holding[i]: chunks with tokens for parts[i:], built from the last part back.
    holding: List[Set[str]] = [set() for _ in parts]
    for start in reversed(range(len(parts))):
        for stop in range(start + 1, len(parts) + 1):
            found = set(shard.containing("".join(parts[start:stop])))
            holding[start] |= found if stop == len(parts) else found & holding[stop]
    return holding[0]


def spelling_share(
    collections: "Mapping[str, LoadedCollection]", identifiers: Tuple[str, ...]
) -> Dict[Tuple[str, str], float]:
    """Each document's share for another spelling of an identifier nobody writes.

    ``ISO-27001`` is "ISO 27001" or "ISO27001" to another author. A document whose
    id is such a spelling is the one asked for; text is worth a mention.
    """
    best: Dict[Tuple[str, str], float] = {}
    for identifier in identifiers:
        if len(identifier) > _MAX_IDENTIFIER or not _RESPACEABLE.fullmatch(identifier):
            continue
        parts = re.findall(r"[a-z]+|[0-9]+", identifier.lower())
        if len(parts) < 2:
            continue
        body = parts[0]
        for left, right in zip(parts, parts[1:]):
            # Two numbers need their separator, or P1-23 would equal P12-3.
            optional = "" if left.isdigit() and right.isdigit() else "?"
            body += rf"[\s_-]{optional}{right}"
        spelling = whole_word(identifier, body)
        documents = _documents(collections)
        mentions = {
            (name, document_key(collection.docs[node_id]))
            for name, collection in collections.items()
            for node_id in _spelled_chunks(collection.lexical, parts)
            if spelling.search(collection.docs[node_id].get_content())
        }
        weight = _MENTION_SHARE * _rarity(len(mentions), len(documents))
        for key in mentions:
            best[key] = max(best.get(key, 0.0), weight)
        for key in documents:
            if spelling.fullmatch(key[1]):
                best[key] = 1.0
    return best


def term_coverage(
    collections: "Mapping[str, LoadedCollection]", terms: Tuple[str, ...]
) -> Dict[Key, float]:
    """The IDF-weighted share of the question's words each chunk contains.

    A word the scope never uses carries the highest IDF, so a question about
    something the scope does not cover stays low everywhere.
    """
    import numpy as np

    shards = {name: item.lexical for name, item in collections.items()}
    total = sum(len(shard) for shard in shards.values())
    covered = {name: np.zeros(len(shard)) for name, shard in shards.items()}
    weight = 0.0
    for term in terms:
        rows = {name: shard.rows_of_stem(term) for name, shard in shards.items()}
        frequency = sum(len(found) for found in rows.values())
        idf = math.log((total - frequency + 0.5) / (frequency + 0.5) + 1.0)
        weight += idf
        for name, found in rows.items():
            covered[name][found] += idf
    return {
        (name, node_id): value / weight
        for name, shard in shards.items()
        for node_id, value in zip(shard.ids, covered[name].tolist())
        if value
    }


@dataclass(frozen=True)
class Evidence:
    """One question's verbatim evidence over one scope."""

    question: Question
    document_share: Mapping[Tuple[str, str], float]
    coverage: Mapping[Key, float]
    #: False when a bare identifier question names nothing the scope contains.
    named: bool
    #: Quoted tokens that are the id of a document in scope.
    quoted_ids: Tuple[str, ...] = ()

    @classmethod
    def gather(
        cls,
        question: Question,
        collections: "Mapping[str, LoadedCollection]",
    ) -> "Evidence":
        shares = literal_share(collections, question.literals)
        for key, share in identifier_share(collections, question.identifiers).items():
            shares[key] = max(share, shares.get(key, 0.0))
        documents = _documents(collections) if question.quoted else set()
        quoted_ids = []
        for token in question.quoted:
            if owners := {key for key in documents if _names_document(token, key[1])}:
                quoted_ids.append(token)
                shares.update(dict.fromkeys(owners, 1.0))
        named = (
            not question.bare
            or bool(shares)
            # Without quoted tokens there is nothing to read every chunk for.
            or bool(question.quoted)
            and any(
                identifier_present(node.get_content(), question.quoted)
                for collection in collections.values()
                for node in collection.docs.values()
            )
        )
        if not named:
            shares = spelling_share(collections, question.quoted + question.identifiers)
            named = bool(shares)
        return cls(
            question=question,
            document_share=shares,
            coverage=term_coverage(collections, question.terms),
            named=named,
            quoted_ids=tuple(quoted_ids),
        )

    def cosine(self, cosine: float, share: float) -> float:
        """The similarity to build on: the embedder's, unless it had no words."""
        if self.question.bare and share > 0.0:
            return max(cosine, BARE_IDENTIFIER_COSINE)
        return cosine

    def share_of(self, key: Key, node: Any) -> float:
        """Verbatim evidence for one chunk, in ``[-1, 1]``."""
        if not self.named:
            return -1.0
        share = 0.0
        if self.document_share:
            share = self.document_share.get((key[0], document_key(node)), 0.0)
        if share < 1.0 and self.question.quoted:
            text = node.get_content()
            others = tuple(t for t in self.question.quoted if t not in self.quoted_ids)
            if identifier_present(text, others):
                return 1.0
            if identifier_present(text, self.quoted_ids):
                return max(share, _MENTION_SHARE)
        return share

    def coverage_lift(self, key: Key) -> float:
        """Signed relevance for the words of the question this chunk uses."""
        # A bare identifier's words are already judged by its share; counting them
        # twice would rank a mention over the named document.
        if self.question.bare or not self.question.terms:
            return 0.0
        return COVERAGE_WEIGHT * (self.coverage.get(key, 0.0) - COVERAGE_NEUTRAL)


__all__: List[str] = [
    "BARE_IDENTIFIER_COSINE",
    "COVERAGE_NEUTRAL",
    "COVERAGE_WEIGHT",
    "Evidence",
    "Question",
    "document_key",
    "identifier_share",
    "literal_share",
    "spelling_share",
    "stem",
    "term_coverage",
]
