"""The documented search-result shape (``indexed.search/1``).

ONE success contract for machine consumers: ``indexed index search --json``
and the MCP tools ``search`` / ``search_collection`` use one builder
(``indexed.mcp.formatting.build_search_payload``). CLI consumers check exit
status before parsing stdout, then branch on ``schema``; MCP has no exit code.
The user-facing field reference lives in ``docs/reference/search-output.md``;
the design record in ``docs/spec/tech/app/app-search-result-contract.md``.

Design rules (issue #108/#109):

- **Document-level facts are stated once.** Collection, source type, document
  id, url and the score semantics belong to the document, not to every chunk
  of it — repeating them per hit was most of the old payload's bulk.
- **A locator is honest.** ``kind`` says what is actually known about where
  the hit sits: a line span for code, a page for paginated documents, a
  heading path for prose, or ``document`` when the source carries no
  position at all. A range is never invented to fill the field.
- **No boilerplate to strip.** Per hit the agent gets a relevance, the raw
  score, the locator and the text — nothing that has to be filtered before
  use.

Version note: bump ``SEARCH_SCHEMA`` on any incompatible change; consumers
are expected to branch on it rather than guess from the key set.
"""

from typing import Any, Dict, List, Literal, NotRequired, TypedDict

from indexed.protocols.history import HistoryLink

#: Schema id emitted in every payload; consumers branch on this.
SEARCH_SCHEMA = "indexed.search/1"

EvidenceMode = Literal["lead", "targeted"]
DEFAULT_EVIDENCE_BYTES = 50_000
PassageReason = Literal["query_terms", "same_section", "neighbor"]

#: Schema id of the bounded-context payload emitted by ``expand``.
EXPAND_SCHEMA = "indexed.expand/1"

#: How precisely a hit's position is known.
#: ``line_span`` > ``page`` > ``headings`` > ``document`` in precision order.
LocatorKind = Literal["line_span", "page", "headings", "document"]


class Locator(TypedDict):
    """Where a hit sits inside its document.

    ``kind`` is load-bearing: read only the keys that kind declares.
    """

    kind: LocatorKind
    # line_span only: the source file, when it differs from the document's
    # ``path`` (a hit inside one file does not repeat the path — the document
    # states it once). 1-BASED INCLUSIVE lines: what ``grep -n`` prints.
    path: NotRequired[str]
    start_line: NotRequired[int]
    end_line: NotRequired[int]
    # page only: 1-based page number for paginated (PDF/DOCX) documents.
    page: NotRequired[int]
    # headings only: the document's heading path down to the chunk.
    headings: NotRequired[List[str]]


class Hit(TypedDict):
    """One matched chunk."""

    relevance: float
    """Higher is better, comparable across collections and engines.

    Normally 0-1 but not clamped: an ``l2_squared`` hit beyond distance 2 goes
    negative (see :func:`indexed.utils.relevance.unified_relevance`).
    """

    score: float
    """The raw engine score; only comparable within one ``score_kind``."""

    locator: Locator
    text: str
    history: NotRequired[List[HistoryLink]]
    """Historical evidence mapped to this passage in the same checkout."""

    chunk: NotRequired[int]
    """This chunk's 0-based position in the document; additive."""

    ref: NotRequired[str]
    """An opaque ``indexed.ref/1`` token naming this exact chunk; store it and
    pass it to ``expand``."""

    url: NotRequired[str]
    """Where this hit opens, when that is narrower than the document's ``url``.

    Present for a hit that comes from a part of the document with its own
    address — an issue comment, for instance: the document is the issue, the
    hit is one comment under it. Omitted otherwise, so a consumer keeps using
    the document's ``url``/``path`` and nothing repeats.
    """

    git: NotRequired[Dict[str, Any]]


class SupportingPassage(TypedDict):
    """A complete indexed chunk from the same document as the lead match."""

    text: str
    locator: Locator
    ref: str
    chunk: int
    reason: PassageReason
    url: NotRequired[str]


class EvidenceBudget(TypedDict):
    mode: EvidenceMode
    max_response_bytes: int
    status: Literal["complete", "truncated", "metadata_exceeds_budget"]
    admitted_hits: int
    omitted_hits: int
    admitted_passages: int
    omitted_passages: int


class RankingStage(TypedDict):
    applied: bool
    candidates: NotRequired[int]
    documents: NotRequired[List[str]]
    reason: NotRequired[
        Literal[
            "disabled",
            "no_exact_match",
            "no_candidates",
            "outside_shortlist",
            "unavailable",
            "unusable_scores",
        ]
    ]


class RankingStatus(TypedDict):
    collection: str
    prerank: RankingStage
    rerank: RankingStage
    delivered: int


class DocumentResult(TypedDict):
    """One matched document and the chunks of it that matched."""

    collection: str
    source_type: NotRequired[str]
    """The collection's reader type (``localFiles``, ``jira``, …); a
    collection-level fact, because a collection is fed by exactly one
    reader. Omitted when the collection's manifest does not say."""

    id: str
    path: NotRequired[str]
    """The document's source file, stated once so its hits need not repeat
    it. Present when hit locators supply exactly one distinct path; multiple
    paths omit this field and remain on the respective hit locators."""

    url: NotRequired[str]
    """Where a human/agent opens the whole document. Omitted when unknown or
    when it only restates ``path`` (``file://<path>``). A relative document url
    is resolved against the collection's reader base when the reader records a
    valid http(s) one; otherwise it stays exactly as the source stated it."""

    document_label: NotRequired[str]
    """A human name for the document (#109): the best hit's heading, else the
    first line of the document text, else the ``path``/``url`` basename, else
    ``id``. Additive — consumers that read ``id`` are unaffected."""

    label_source: NotRequired[str]
    """Where ``document_label`` came from: ``title``, ``heading``, ``text``,
    ``path`` or ``id`` — so the choice is auditable, never a guess."""

    git: NotRequired[Dict[str, Any]]
    """Optional last-commit provenance for a current indexed file."""

    score_kind: str
    """``l2_squared`` (v1), ``cosine`` or ``rerank`` (v2) — what ``score``
    means for this document."""

    hits: List[Hit]
    supporting_passages: NotRequired[List[SupportingPassage]]


class Counts(TypedDict):
    documents: int
    hits: int


class CollectionError(TypedDict):
    collection: str
    error: str


#: What became of one source this search intended to use.
#:
#: ``ok`` answered (zero matches for this query is still ``ok`` — see
#: ``empty``); ``empty`` indexes no documents at all, so nothing could ever
#: match; ``missing`` the workspace selection names it but the store does not
#: have it; ``unusable`` present but has no usable index; ``failed`` the engine
#: raised while searching it.
SourceStatus = Literal["ok", "empty", "missing", "unusable", "failed"]


class SourceState(TypedDict):
    """One declared source and whether it answered this query.

    ``sources`` exists so a payload can say *I was asked for three sources and
    one of them did not answer*. Before it, ``collections`` (what answered) and
    ``collection_errors`` (what complained) were both derived from the engine's
    own dict, so a source that was never built or whose index vanished left no
    trace — indistinguishable from a corpus that only ever had the others.
    """

    collection: str
    source_type: NotRequired[str]
    """The collection's reader type, when the store says (``github``,
    ``localFiles``, …). Omitted when it is unknown — a missing source has none."""

    status: SourceStatus
    documents: NotRequired[int]
    """Documents the collection indexes — not what this query matched. Absent
    when the source could not be inspected."""

    refreshed_at: NotRequired[str]
    """The manifest's ``updatedTime``. Absent when it states no time, or the
    source could not be inspected."""

    hits: NotRequired[int]
    """Hits this query returned from the source; absent when it was not searched."""

    error: NotRequired[str]
    """Why the source is not ``ok``, naming the source and the remedy."""


class ExpandReference(TypedDict):
    """The decoded fields a hit's ``ref`` token names."""

    collection: str
    document_id: str
    chunk: int
    digest: str


class ExpandDocument(TypedDict):
    """The document a window belongs to, named as ``indexed.search/1`` names it."""

    collection: str
    source_type: NotRequired[str]
    id: str
    path: NotRequired[str]
    url: NotRequired[str]
    document_label: NotRequired[str]
    label_source: NotRequired[str]
    chunk_count: int
    refreshed_at: NotRequired[str]


class ExpandAnchor(TypedDict):
    chunk: int
    digest: str
    returned: bool


class ExpandWindow(TypedDict):
    first_chunk: int
    last_chunk: int
    returned_chunks: int
    requested_before: int
    requested_after: int
    chunks_omitted: int


class ExpandLimits(TypedDict):
    max_chunks: int
    max_chars: int


class ExpandTruncated(TypedDict):
    chunks: bool
    chars: bool


class ExpandChunk(TypedDict):
    """One returned chunk; ``role`` separates the match from added context."""

    chunk: int
    role: Literal["before", "match", "after"]
    locator: Locator
    text: str


class ExpandPayload(TypedDict):
    """The whole ``indexed.expand/1`` machine payload, for both surfaces."""

    schema: str
    reference: ExpandReference
    document: ExpandDocument
    anchor: ExpandAnchor
    window: ExpandWindow
    limits: ExpandLimits
    truncated: ExpandTruncated
    chunks: List[ExpandChunk]


class ScopeNote(TypedDict):
    """Why a search read more than a repository's own selection."""

    kind: str
    note: str


class SearchPayload(TypedDict):
    """The whole machine payload, for both surfaces."""

    schema: str
    query: str
    counts: Counts
    collections: List[str]
    """Collections that were searched. A collection whose requested git option
    was skipped is still listed — its rows came back unfiltered — and also
    carries a ``collection_errors`` entry."""

    collection_errors: List[CollectionError]
    """Always present, empty when every request was carried out as asked. An
    entry means *something was not done as asked*, not necessarily "this
    collection failed": a failed collection is absent from ``collections``,
    while a skipped git filter/re-rank leaves the collection in ``collections``
    with its rows unfiltered or similarity-ordered."""

    sources: List[SourceState]
    """One entry per collection this request intended to search, in scope
    order, always present. A source that did not answer is ``missing``,
    ``unusable``, ``empty`` or ``failed`` WITH an ``error`` — never silence, and
    never a bare zero-hit result. Collections the engine answered but the caller
    never declared are appended, so this is a superset of ``collections``."""

    documents: List[DocumentResult]
    evidence: NotRequired[EvidenceBudget]
    ranking: NotRequired[List[RankingStatus]]

    scope: NotRequired[ScopeNote]
    """Present only when no ``indexed.toml`` applied and the whole global store
    was searched."""


__all__ = [
    "EXPAND_SCHEMA",
    "SEARCH_SCHEMA",
    "CollectionError",
    "Counts",
    "DocumentResult",
    "EvidenceMode",
    "ExpandChunk",
    "ExpandPayload",
    "Hit",
    "Locator",
    "LocatorKind",
    "SearchPayload",
    "SourceState",
    "SourceStatus",
]
