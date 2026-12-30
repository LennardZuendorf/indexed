"""The machine-readable search payload (``indexed.search/1``).

This is the success result shape for machine consumers: the MCP ``search`` /
``search_collection`` tools return it, and the CLI emits it under
``indexed index search --json`` (``--simple-output`` is the legacy alias).
CLI consumers check exit status before JSON parsing; escaping errors can write
non-JSON stdout. Normal JSON and MCP responses discriminate on ``schema``.
The contract is typed in ``indexed.protocols.results`` and documented for users
in ``docs/reference/search-output.md``; ``docs/spec/tech/app/app-search-result-contract.md``
stays the design record (issues #108/#109).

Shape, in one breath: documents grouped, each stating its collection, source
type, id, url, git provenance (when it was asked for and git answered) and
score semantics ONCE; each hit carrying only its relevance, raw score, locator
and text — plus `sources`, one record per source the request *intended* to
search saying whether it answered.

`sources` is the honesty half (issue #340). `collections` and
`collection_errors` are derived from what the engine returned, so a source that
was never built, whose index was deleted, or that indexes nothing used to leave
no trace at all: "two sources answered" and "three were meant to, one died"
looked identical. The builder never invents a source: callers pass the intended
scope they resolved (see `indexed.cli.search_sources`), and an undeclared
collection the engine did answer is appended as `ok` — or as `failed` when the
engine returned an error for it — rather than hidden.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, cast

from indexed.core.result_identity import is_identity_text, result_identity
from indexed.protocols.reference import reference_for_chunk
from indexed.protocols.results import (
    DEFAULT_EVIDENCE_BYTES,
    SEARCH_SCHEMA,
    EvidenceBudget,
    EvidenceMode,
    Hit,
    SourceState,
    SourceStatus,
)
from indexed.utils.git_meta import (
    filter_skip_message,
    line_blame_skip_message,
    provenance_skip_message,
    rerank_skip_message,
)
from indexed.utils.provenance import (
    build_locator,
    chunk_parts,
    refreshed_at,
    strip_context_prefix,
)
from indexed.utils.relevance import V1_SCORE_KIND, unified_relevance

#: Precision of emitted floats; ranking retains full precision internally.
_SCORE_DECIMALS = 4

#: ``sources`` is a per-source verdict, not a second document list: a record
#: that is not ``ok`` always carries an ``error``, because a silent status is the
#: failure this field exists to prevent.
_NON_OK_STATUSES = frozenset({"empty", "missing", "unusable", "failed"})

#: Fallback wording when a caller passes a verdict without an explanation. A
#: status with no sentence beside it is the silence this field exists to remove.
_STATUS_DEFAULT_ERROR = {
    "empty": "indexes no documents, so nothing can match; re-run indexing for it.",
    "missing": "is not in the store; re-create or re-index it.",
    "unusable": "has no usable index; re-index it.",
    "failed": "could not be searched.",
}


@dataclass(frozen=True)
class FloorOutcome:
    """Raw engine results after the relevance floor, and what the floor did."""

    results: Dict[str, Any]
    candidates: int
    rejected_hits: int
    rejected_documents: int = 0
    top_rejected_relevance: Optional[float] = None

    @property
    def abstained(self) -> bool:
        """Candidates existed and none cleared the floor.

        Nothing matched at all is a different answer, so an empty candidate
        list is not an abstention.
        """
        return self.candidates > 0 and self.candidates == self.rejected_hits


#: ``scope`` on a payload no ``indexed.toml`` placed.
GLOBAL_STORE_SCOPE = {
    "kind": "global_store",
    "note": "No indexed.toml applies: the whole global store is in scope.",
}


def order_content_first(document: Dict[str, Any], hits: List[Hit]) -> List[Hit]:
    """Order one document's hits so a passage always precedes its own name.

    A document's synthetic ``chunk 0`` holds the file name, and on a query that
    names the file it out-scores every passage of that document (a near-pure
    vector: the query terms *are* the name). The name match is real — filename
    search is a capability, pinned by
    ``tests/integration/test_path_independent_relevance.py`` — but it must not stand
    where the passage should: ``hits[0].text`` is what a reader and an agent
    read first, and a path teaches nothing. Stable sort: relevance order is kept
    within each group.
    """
    return sorted(
        hits,
        key=lambda hit: is_identity_text(
            hit.get("text"),
            document_id=document.get("id"),
            path=document.get("path"),
            url=document.get("url"),
        ),
    )


def apply_relevance_floor(
    raw_results: Dict[str, Any], min_relevance: Optional[float]
) -> FloorOutcome:
    """Drop hits below ``min_relevance`` in unified relevance (#397).

    The comparison happens in ``unified_relevance`` because the engines report
    opposite units — v1 a squared-L2 distance (lower better), v2 a cosine
    (higher better) — and one configured number has to mean one thing across a
    mixed scope. The floor is a relevance floor, not an error: a collection that
    answered is left `ok` even when nothing it returned cleared the bar, so
    abstention stays distinguishable from a failed source. ``None`` and ``0``
    keep every hit.

    What the floor removed is counted, not discarded: a consumer that is told
    only "no documents" cannot tell a well-calibrated refusal (every candidate
    far away) from a miscalibrated one (the answer was the next band down).
    ``rejected_hits``, ``rejected_documents`` (documents that lost every hit)
    and ``top_rejected_relevance`` are those counts, computed over exactly the
    candidates this call saw — the engine's output caps decide which hits reach
    the floor, so the cost is stated for this search, not for the whole corpus.

    Hits that only restate their document's identity (the synthetic ``chunk 0``
    holding the file path) are a legitimate *name* match — filename search works
    and stays — so the floor judges them like any other hit. Only their
    *position* within a document is decided elsewhere
    (:func:`order_content_first`).
    """
    if min_relevance is None or min_relevance <= 0:
        return FloorOutcome(raw_results, candidates=0, rejected_hits=0)
    candidates = 0
    rejected = 0
    rejected_documents = 0
    top_rejected: Optional[float] = None
    filtered: Dict[str, Any] = {}
    for collection_name, collection_data in raw_results.items():
        if not isinstance(collection_data, dict) or "error" in collection_data:
            filtered[collection_name] = collection_data
            continue
        score_kind = collection_data.get("scoreKind") or V1_SCORE_KIND
        documents = []
        for document in collection_data.get("results", []) or []:
            kept_chunks = []
            rejected_in_document = 0
            for chunk in document.get("matchedChunks", []) or []:
                candidates += 1
                raw_score = float(chunk.get("score", 0.0) or 0.0)
                relevance = unified_relevance(raw_score, score_kind)
                if relevance >= min_relevance:
                    kept_chunks.append(chunk)
                else:
                    rejected += 1
                    rejected_in_document += 1
                    if top_rejected is None or relevance > top_rejected:
                        top_rejected = relevance
            if kept_chunks:
                documents.append({**document, "matchedChunks": kept_chunks})
            # A document counts as suppressed when the payload will not show it
            # AND the floor removed at least one of its hits. The empty-text
            # check mirrors the payload's own keep rule (`build_search_payload`
            # skips a chunk with no text), so the two rules cannot disagree: a
            # document whose only emittable-looking hit carries no text vanishes
            # for that reason, not because of the floor, and is not counted.
            emittable = (
                any(chunk_parts(chunk)[0] for chunk in kept_chunks)
                if kept_chunks
                else False
            )
            if not emittable and rejected_in_document:
                rejected_documents += 1
        filtered[collection_name] = {**collection_data, "results": documents}
    return FloorOutcome(
        filtered,
        candidates=candidates,
        rejected_hits=rejected,
        rejected_documents=rejected_documents,
        top_rejected_relevance=top_rejected,
    )


def build_search_payload(
    raw_results: Dict[str, Any],
    query: str,
    *,
    sources: Optional[Sequence[Mapping[str, Any]]] = None,
    min_relevance: Optional[float] = None,
    abstained: bool = False,
    suppressed_hits: int = 0,
    suppressed_documents: int = 0,
    top_suppressed_relevance: Optional[float] = None,
    global_fallback: bool = False,
    evidence_mode: EvidenceMode = "lead",
    max_response_bytes: int | None = None,
) -> Dict[str, Any]:
    """Turn the core search result into the documented payload.

    ``raw_results`` maps collection name -> per-collection result, as returned
    by ``indexed.core.engine.search`` (v1 or v2). Each collection may carry
    ``error``, ``results`` and — from this schema on — ``sourceType`` and
    ``scoreKind``. Collections arrive already fetched with matched-chunk
    content (``include_matched_chunks=True``), because the locator and the
    text both live in a chunk's ``content``/``metadata``.

    ``sources`` is the *intended* scope, in order, as resolved by the caller
    (``indexed.cli.search_sources.declare_sources``): ``{"collection": str,
    "status"?, "source_type"?, "documents"?, "refreshed_at"?, "error"?}``.
    Absent means "no intent beyond what the engine answered", which is what a
    test double and an ad-hoc caller have; the answered collections then become
    the source list.

    ``min_relevance`` is the floor the caller already applied to
    ``raw_results`` (see :func:`apply_relevance_floor`); passing it states the
    floor on the payload, with ``abstained`` saying whether candidates existed
    and none cleared it. Both are omitted when no floor was configured, so a
    direct caller and the eval harness see the pre-#397 shape.

    The floor's *cost* travels with it: ``suppressed_hits`` and
    ``suppressed_documents`` say how many hits (and how many documents that lost
    every hit) it removed, and ``top_suppressed_relevance`` is the best relevance
    among them. Together they answer the question ``abstained: true`` cannot —
    was the evidence far away, or was it the next band down? They are emitted
    exactly when the floor is, and never without a value (a search that
    suppressed nothing states ``0``, an absent floor states nothing).

    ``global_fallback`` adds ``scope``: no definition applied to this request.
    """
    collection_errors: List[Dict[str, Any]] = []
    searched: List[str] = []
    freshness: List[Dict[str, Any]] = []
    ranking: List[Dict[str, Any]] = []
    exact_documents: set[Tuple[str, str]] = set()
    # Declarations decide a source's verdict when the engine cannot (missing,
    # unusable, empty), so their error replaces the engine's lookalike one.
    declared: Dict[str, Mapping[str, Any]] = {
        str(entry["collection"]): entry for entry in sources or ()
    }
    # (collection, document key) -> document payload under construction.
    documents: Dict[Tuple[str, str], Dict[str, Any]] = {}
    # Flat ranking list; grouping happens after the sort, so a document's
    # position reflects its BEST hit (v1 `__build_results` semantics).
    ranked: List[Tuple[float, Tuple[str, str], Hit]] = []
    pending_refs: List[Tuple[Hit, str]] = []
    hits_per_collection: Dict[str, int] = {}

    for collection_name, collection_data in raw_results.items():
        declaration = declared.get(collection_name)
        if declaration is not None and declaration.get("status") in _NON_OK_STATUSES:
            # The caller already knows why this one did not answer; its verdict
            # and wording win over whatever the engine put in the dict.
            continue

        if isinstance(collection_data, dict) and "error" in collection_data:
            # The failure becomes a `failed` record in `sources` below, which
            # mirrors it into `collection_errors` exactly once — appending it
            # here too repeated every declared engine failure (#340 review).
            continue

        if not isinstance(collection_data, dict):
            continue

        # A requested changed_since the collection could not honour is reported
        # here too: unfiltered rows arriving under a "changed only" request are
        # a defect, not a quiet degrade (#279 review, finding 1).
        git_filter = collection_data.get("gitFilter")
        if isinstance(git_filter, dict) and git_filter.get("applied") is False:
            collection_errors.append(
                {
                    "collection": collection_name,
                    "error": filter_skip_message(git_filter),
                }
            )
        # Same rule for a requested git re-rank (#144): rows that were not
        # re-ranked must not look re-ranked.
        git_rerank = collection_data.get("gitRerank")
        if isinstance(git_rerank, dict) and git_rerank.get("applied") is False:
            collection_errors.append(
                {
                    "collection": collection_name,
                    "error": rerank_skip_message(git_rerank),
                }
            )
        # And for the two annotations (dogfood M7): a v1 collection returns no
        # git block at all, so a requested provenance/blame that produced none
        # must say why rather than read as "this file has no commit".
        for status_key, message in (
            ("gitProvenance", provenance_skip_message),
            ("gitLineBlame", line_blame_skip_message),
        ):
            status = collection_data.get(status_key)
            if isinstance(status, dict) and status.get("applied") is False:
                collection_errors.append(
                    {
                        "collection": collection_name,
                        "error": message(status),
                    }
                )

        verdict = collection_data.get("freshness")
        if isinstance(verdict, dict):
            freshness.append({"collection": collection_name, **verdict})

        searched.append(collection_name)
        if isinstance(stages := collection_data.get("rankingStages"), dict):
            ranking.append({"collection": collection_name, **stages, "delivered": 0})
        raw_score_kind = collection_data.get("scoreKind")
        # A collection is fed by exactly one reader, so its source type is a
        # document-level fact. Absent when the manifest does not say (a v1
        # collection built before the field existed) — never guessed.
        source_type = collection_data.get("sourceType")
        score_kind = raw_score_kind or V1_SCORE_KIND
        # The reader's base URL, already projected by the engine (#109): a
        # relative document url is resolved against it, exactly as the CLI does.
        source_url = collection_data.get("sourceUrl")

        for doc in collection_data.get("results", []) or []:
            doc_id = str(doc.get("id", ""))
            doc_url = doc.get("url") or ""
            key = (collection_name, doc_id)
            if doc.get("exactMatch"):
                exact_documents.add(key)
            if key not in documents:
                # Key order is the documented one (docs/spec/tech/app/app-search-result-contract.md):
                # document facts first, hits last.
                entry: Dict[str, Any] = {"collection": collection_name}
                if source_type:
                    entry["source_type"] = source_type
                entry["id"] = doc_id
                if doc_url:
                    entry["url"] = doc_url
                # Document-level provenance, present only when --git-provenance
                # found a commit for this file (v2 files collections); absent
                # otherwise. Facts about the file, so they sit on the document
                # rather than repeated on every hit (#279 x #297 result shape).
                git = doc.get("git")
                if isinstance(git, dict):
                    entry["git"] = git
                entry["score_kind"] = score_kind
                entry["hits"] = []
                # Identity inputs for `_finalize_document` (#109): the collection's
                # reader base and the document's own text (v1 `include_full_text`
                # only). Both are internal until the label is derived.
                entry["_identity_base"] = source_url
                doc_text = doc.get("text")
                entry["_identity_text"] = doc_text if isinstance(doc_text, str) else ""
                documents[key] = entry  # type: ignore[assignment]
                if evidence_mode == "targeted":
                    entry["_supporting_passages"] = _supporting_passages(
                        collection_name, collection_data.get("generation"), doc
                    )

            for chunk_data in doc.get("matchedChunks", []) or []:
                text, metadata = chunk_parts(chunk_data)
                if not text:
                    continue
                raw_score = float(chunk_data.get("score", 0.0) or 0.0)
                locator = build_locator(metadata, doc_url)
                relevance = unified_relevance(raw_score, score_kind)
                hit: Hit = {
                    "relevance": round(relevance, _SCORE_DECIMALS),
                    "score": round(raw_score, _SCORE_DECIMALS),
                    "locator": locator,
                    "text": strip_context_prefix(text, metadata),
                }
                # The reference names this exact stored chunk: hash the RAW
                # text (before the display-only prefix strip) that expand reads.
                chunk_number = chunk_data.get("chunkNumber")
                if isinstance(chunk_number, int) and not isinstance(chunk_number, bool):
                    hit["chunk"] = chunk_number
                    # Deferred: a reference is ~33 bytes of new payload on every
                    # hit, and the documented payload ceiling is a promise to the
                    # caller. Admission happens once the payload is assembled, so
                    # the ceiling wins and the best-ranked hits keep their handle.
                    token = reference_for_chunk(
                        collection_name,
                        doc.get("id"),
                        chunk_number,
                        text,
                        generation=collection_data.get("generation"),
                    )
                    if token is not None:
                        pending_refs.append((hit, token))
                # A comment has its own address under the issue: state it on the
                # hit, because "the issue" would send a reader to the wrong place
                # (#340 R1). Only when it says more than the document already does.
                comment_url = metadata.get("commentUrl")
                if (
                    isinstance(comment_url, str)
                    and comment_url
                    and comment_url != doc_url
                ):
                    hit["url"] = comment_url
                if chunk_data.get("history"):
                    hit["history"] = chunk_data["history"]
                line_git = chunk_data.get("git")
                if isinstance(line_git, dict):
                    hit["git"] = line_git
                ranked.append((relevance, key, hit))
                hits_per_collection[collection_name] = (
                    hits_per_collection.get(collection_name, 0) + 1
                )

    # Best first. Ties keep discovery order: sort is stable.
    ranked.sort(key=lambda item: (item[1] in exact_documents, item[0]), reverse=True)
    ordered: List[Dict[str, Any]] = []
    admitted: set[Tuple[str, str]] = set()
    for _, key, hit in ranked:
        documents[key]["hits"].append(hit)
        # Documents appear in the order their BEST hit does.
        if key not in admitted:
            admitted.add(key)
            ordered.append(documents[key])

    # A document's own name never stands where its passage should: `hits[0]` is
    # what a reader and an agent read first, and a path teaches nothing. The name
    # match itself stays (filename search is a capability, not a bug).
    for entry in ordered:
        entry["hits"] = order_content_first(entry, entry["hits"])

    documents_out = [_finalize_document(doc) for doc in ordered]

    source_states = _build_sources(
        sources=sources,
        raw_results=raw_results,
        collections=searched,
        hits_per_collection=hits_per_collection,
    )
    # A source record that is not `ok` is an error the flat list must also name,
    # so a consumer (or renderer) predating `sources` is never told less.
    for state in source_states:
        if state["status"] == "ok":
            continue
        collection_errors.append(
            {"collection": state["collection"], "error": state.get("error", "")}
        )

    # `collections` lists what was SEARCHED. A source that answered `empty` or
    # `failed` matched nothing because it answered nothing, so listing it here
    # would let a consumer read a dead source as a legitimate no-match. This is
    # the documented contract (docs/reference/search-output.md): every non-`ok`
    # source is absent from `collections` and named in `sources` instead.
    non_ok = {state["collection"] for state in source_states if state["status"] != "ok"}
    answered_collections = [name for name in searched if name not in non_ok]
    answered_freshness = [
        entry for entry in freshness if entry["collection"] not in non_ok
    ]

    payload = {
        "schema": SEARCH_SCHEMA,
        "query": query,
        "counts": {"documents": len(documents_out), "hits": len(ranked)},
        "collections": answered_collections,
        "collection_errors": collection_errors,
        "sources": source_states,
        "documents": documents_out,
    }
    if min_relevance is not None:
        payload["abstained"] = bool(abstained)
        payload["min_relevance"] = min_relevance
        # The floor is stated with its cost, so a consumer can tell a refusal
        # from an absence and a well-calibrated refusal from a near miss.
        payload["suppressed_hits"] = int(suppressed_hits)
        payload["suppressed_documents"] = int(suppressed_documents)
        if top_suppressed_relevance is not None:
            payload["top_suppressed_relevance"] = round(top_suppressed_relevance, 4)
    if answered_freshness:
        payload["freshness"] = answered_freshness
    if global_fallback:
        payload["scope"] = dict(GLOBAL_STORE_SCOPE)
    if ranking:
        payload["ranking"] = ranking
        by_collection = {row["collection"]: row for row in ranking}
        for doc in documents_out:
            if (row := by_collection.get(doc["collection"])) is not None:
                row["delivered"] += 1
    if max_response_bytes is not None or evidence_mode == "targeted":
        for hit, token in pending_refs:
            hit["ref"] = token
        _pack_evidence(
            payload,
            evidence_mode,
            max_response_bytes
            if max_response_bytes is not None
            else DEFAULT_EVIDENCE_BYTES,
        )
    else:
        _admit_references(payload, pending_refs)
    return payload


def _supporting_passages(
    collection: str, generation: str | None, document: dict[str, Any]
) -> list[dict[str, Any]]:
    passages = []
    doc_url = document.get("url") or ""
    for candidate in document.get("supportingPassages", ()):
        text, metadata = chunk_parts(candidate)
        number = candidate.get("chunkNumber")
        ref = reference_for_chunk(
            collection, document["id"], number, text, generation=generation
        )
        if ref is None:
            continue
        passage = {
            "text": strip_context_prefix(text, metadata),
            "locator": build_locator(metadata, doc_url),
            "ref": ref,
            "chunk": number,
            "reason": candidate["reason"],
        }
        comment_url = metadata.get("commentUrl")
        if isinstance(comment_url, str) and comment_url and comment_url != doc_url:
            passage["url"] = comment_url
        passages.append(passage)
    return passages


def compact_search_json(payload: Any) -> str:
    """Canonical representation for measuring the negotiated response budget."""
    return json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def _pack_evidence(payload: dict[str, Any], mode: EvidenceMode, cap: int) -> None:
    """Pack one lead per document, then support and other matches in rounds."""
    candidates = payload["documents"]
    documents: list[dict[str, Any]] = []
    hits_remaining = payload["counts"]["hits"]
    passages_remaining = sum(
        len(doc.get("supporting_passages", ())) for doc in candidates
    )
    budget: EvidenceBudget = {
        "mode": mode,
        "max_response_bytes": cap,
        "status": "truncated" if hits_remaining or passages_remaining else "complete",
        "admitted_hits": 0,
        "omitted_hits": hits_remaining,
        "admitted_passages": 0,
        "omitted_passages": passages_remaining,
    }
    payload["evidence"] = budget
    # Keep the payload's documents array empty while measuring metadata changes.
    payload["documents"] = []
    counts = payload["counts"]
    counts.update(hits=0, documents=0)
    sources = {row["collection"]: row for row in payload["sources"] if "hits" in row}
    ranking = {row["collection"]: row for row in payload.get("ranking", ())}
    for row in sources.values():
        row["hits"] = 0
    for row in ranking.values():
        row["delivered"] = 0

    def byte_size(value: Any) -> int:
        return len(compact_search_json(value).encode("utf-8"))

    def update_status() -> None:
        budget["status"] = (
            "truncated"
            if budget["omitted_hits"] or budget["omitted_passages"]
            else "complete"
        )

    def fits(document_bytes: int) -> bool:
        update_status()
        return byte_size(payload) + document_bytes <= cap

    if not fits(0):
        budget["status"] = "metadata_exceeds_budget"
        return

    def count_hit(name: str, delta: int) -> None:
        counts["hits"] += delta
        if name in sources:
            sources[name]["hits"] += delta
        budget["admitted_hits"] += delta
        budget["omitted_hits"] -= delta

    def count_doc(name: str, delta: int) -> None:
        counts["documents"] += delta
        if name in ranking:
            ranking[name]["delivered"] += delta

    admitted = []
    document_bytes = 0
    for candidate in candidates:
        name = candidate["collection"]
        row = {**candidate, "hits": candidate["hits"][:1]}
        row.pop("supporting_passages", None)
        cost = byte_size(row) + int(bool(documents))
        count_hit(name, 1)
        count_doc(name, 1)
        if fits(document_bytes + cost):
            documents.append(row)
            admitted.append((candidate, row))
            document_bytes += cost
        else:
            count_hit(name, -1)
            count_doc(name, -1)

    for field in ("supporting_passages", "hits"):
        is_hit = field == "hits"
        for index in range(
            int(is_hit),
            max((len(doc.get(field, ())) for doc, _ in admitted), default=0),
        ):
            for candidate, row in admitted:
                entries = candidate.get(field, ())
                if index >= len(entries):
                    continue
                name = row["collection"]
                value = entries[index]
                # Existing nonempty arrays pay a comma and one value. A first
                # supporting passage also pays for its new object member.
                cost = 1 + (
                    byte_size(value)
                    if field in row
                    else byte_size({field: [value]}) - 2
                )
                if is_hit:
                    count_hit(name, 1)
                else:
                    budget["admitted_passages"] += 1
                    budget["omitted_passages"] -= 1
                if fits(document_bytes + cost):
                    row.setdefault(field, []).append(value)
                    document_bytes += cost
                    continue
                if is_hit:
                    count_hit(name, -1)
                else:
                    budget["admitted_passages"] -= 1
                    budget["omitted_passages"] += 1

    update_status()
    payload["documents"] = documents


#: The documented ceiling for one search payload (``docs/reference/search-output.md``).
MAX_PAYLOAD_BYTES = 50_000


def _admit_references(
    payload: Dict[str, Any], pending: Sequence[Tuple[Hit, str]]
) -> None:
    """Add ``ref`` tokens best-first while the payload stays inside the ceiling.

    A reference is the storable handle for a hit, but it is optional payload: the
    size promise is not. Admitting by rank means the hits a caller is most likely
    to follow are the ones that keep their handle, and a bounded fallback that is
    already near the ceiling still returns, rather than being refused or silently
    widened.

    The ceiling bounds the *payload*, so it cannot always make room for a handle:
    a broad ``--limit`` produces an answer whose documents and excerpts alone are
    past the budget — measured on the dogfood scope, ``--limit 50`` returned 154
    hits, all carrying ``chunk``, none carrying ``ref``. Those hits are still valid
    results, but nothing in the payload said the handles were gone, and "re-run the
    search" cannot recover them. So an answer that lost handles states the loss
    once, in ``refs``: ``admitted`` kept, ``omitted`` dropped. An answer that keeps
    every handle carries no ``refs`` key at all, so the ordinary payload is
    unchanged byte for byte.
    """
    if not pending:
        return
    budget = MAX_PAYLOAD_BYTES
    # Measure with the same serialisation the caller and the tests use, then add
    # the exact per-reference cost; one final measurement corrects any drift.
    size = len(json.dumps(payload))
    admitted: List[Hit] = []
    for hit, token in pending:
        cost = len(json.dumps({"ref": token})) - len(json.dumps({}))
        if size + cost > budget:
            break
        hit["ref"] = token
        admitted.append(hit)
        size += cost
    if len(admitted) == len(pending):
        return
    notice: Dict[str, int] = {
        "admitted": len(admitted),
        "omitted": len(pending) - len(admitted),
    }
    payload["refs"] = notice
    # The notice is not optional payload either, so it is paid for out of the
    # handles first: the result set is never trimmed to make room for bookkeeping.
    while admitted and len(json.dumps(payload)) > budget:
        admitted.pop().pop("ref", None)
        notice["admitted"] = len(admitted)
        notice["omitted"] = len(pending) - len(admitted)


def _build_sources(
    *,
    sources: Optional[Sequence[Mapping[str, Any]]],
    raw_results: Dict[str, Any],
    collections: List[str],
    hits_per_collection: Dict[str, int],
) -> List[SourceState]:
    """One ``sources`` record per intended source, then any undeclared answerer.

    The caller's declaration decides the verdict where it has one; otherwise the
    engine's own answer does: an ``error`` entry is ``failed``, an answered
    collection is ``ok``. A declared name the engine never mentioned was not
    searched — it keeps the caller's ``missing``/``unusable`` and its error,
    which is precisely the case that used to disappear. A failure the caller
    never declared (no selection, ``--collection``) is still a source that was
    handed to the engine, so it is appended as ``failed`` rather than left to
    ``collection_errors`` alone.
    """
    states: List[SourceState] = []
    seen: set[str] = set()
    for declaration in sources or ():
        name = str(declaration["collection"])
        if name in seen:
            continue
        seen.add(name)
        data = raw_results.get(name)
        declared_status = declaration.get("status")
        documents = declaration.get("documents")
        if declared_status in _NON_OK_STATUSES:
            status: SourceStatus = cast(SourceStatus, declared_status)
        elif isinstance(data, dict) and "error" in data:
            status = "failed"
        else:
            status = "ok"
        # R3: a source that indexes nothing is NEVER `ok`. Two statements can
        # say so, and either is enough: the manifest counts zero documents, or
        # the index the engine just opened holds zero vectors (a partially
        # rebuilt collection still claims documents it can no longer match).
        if status == "ok" and _indexes_nothing(data, documents):
            status = "empty"
            documents = 0

        state: Dict[str, Any] = {"collection": name}
        source_type = declaration.get("source_type") or (
            data.get("sourceType") if isinstance(data, dict) else None
        )
        if source_type:
            state["source_type"] = str(source_type)
        state["status"] = status
        if isinstance(documents, int):
            state["documents"] = documents
        # The searched index states its own age; the status may be an older read.
        stamp = refreshed_at(
            data.get("refreshedAt") if isinstance(data, dict) else None
        ) or declaration.get("refreshed_at")
        if stamp:
            state["refreshed_at"] = stamp
        if status == "ok" and name in collections:
            state["hits"] = hits_per_collection.get(name, 0)
        if status != "ok":
            engine_error = data.get("error") if isinstance(data, dict) else None
            state["error"] = str(
                declaration.get("error")
                or engine_error
                or f"Collection '{name}' {_STATUS_DEFAULT_ERROR[status]}"
            )
        states.append(cast(SourceState, state))

    for name, data in raw_results.items():
        if name in seen:
            continue
        seen.add(name)
        if not isinstance(data, dict):
            continue
        if "error" in data:
            # An undeclared failure is still a source the request meant to use:
            # without this it would vanish from `sources` while lingering in
            # `collection_errors` (#340 review).
            states.append(
                {
                    "collection": name,
                    "status": "failed",
                    "error": str(data["error"]),
                }
            )
            continue
        if name not in collections:
            continue
        hits = hits_per_collection.get(name, 0)
        source_type = data.get("sourceType")
        # The same R3 verdict applies with no declaration to carry a document
        # count: the opened index is the only witness. `indexSize == 0` means
        # nothing could have matched, so an `ok` with zero hits would be the
        # silent failure #340 exists to prevent (a caller that hands the
        # engine a scope without declaring it).
        status: SourceStatus = "empty" if _indexes_nothing(data, None) else "ok"
        answered: Dict[str, Any] = {"collection": name}
        if source_type:
            answered["source_type"] = str(source_type)
        answered["status"] = status
        if status == "empty":
            answered["documents"] = 0
        if status == "ok":
            answered["hits"] = hits
        else:
            answered["error"] = f"Collection '{name}' {_STATUS_DEFAULT_ERROR[status]}"
        states.append(cast(SourceState, answered))

    return states


def _indexes_nothing(data: Any, documents: Optional[int]) -> bool:
    """Whether a source can match nothing: its index is empty or its count is 0.

    ``indexSize`` comes from the index the engine actually opened, so it beats a
    manifest that still claims documents; ``documents`` is the caller's declared
    count when there is one. Either witness is enough (#340 R3).
    """
    if isinstance(data, dict) and data.get("indexSize") == 0:
        return True
    return documents == 0


def _best_heading(hits: List[Hit]) -> Optional[str]:
    """The deepest non-empty heading of the document's best hit, if any.

    The best hit is the one a reader opens first, so its heading path is the
    most useful name for the document; a hit with no headings contributes none.
    """
    if not hits:
        return None
    locator = hits[0].get("locator") or {}
    if locator.get("kind") != "headings":
        return None
    headings = locator.get("headings")
    if not isinstance(headings, list):
        return None
    for value in reversed(headings):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _finalize_document(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Hoist the repeated per-hit path/url onto the document, then reorder keys.

    A document's hits nearly always sit in the same file, so repeating an
    absolute path on every hit is exactly the boilerplate this shape exists to
    remove (it measured LARGER than the payload it replaced). The path is
    stated once on the document and stripped from the hits when exactly one
    distinct locator path exists. Multiple paths omit document ``path`` and
    stay on their respective locators. Likewise a ``file://`` url that only
    restates the path carries no extra information and is dropped.
    """
    hits: List[Hit] = doc["hits"]
    paths = {h["locator"].get("path") for h in hits if h["locator"].get("path")}
    doc_path: Optional[str] = None
    if len(paths) == 1:
        doc_path = next(iter(paths))
        for hit in hits:
            hit["locator"].pop("path", None)

    # One identity projection for every surface (#109): the label names the
    # document, `label_source` says where that name came from, and a relative
    # url is resolved only when the collection's reader gave a real base.
    # The stored document `path` is a naming hint only for the locator-derived
    # field; v1's raw `path` names the on-disk JSON, so it never becomes a label.
    doc.pop("_identity_path", None)
    identity = result_identity(
        document_id=doc["id"],
        heading=_best_heading(hits),
        text=doc.pop("_identity_text", None),
        url=doc.get("url") or None,
        path=doc_path,
        base_url=doc.pop("_identity_base", None),
    )

    out: Dict[str, Any] = {"collection": doc["collection"]}
    if doc.get("source_type"):
        out["source_type"] = doc["source_type"]
    out["id"] = doc["id"]
    if doc_path:
        out["path"] = doc_path
    doc_url = identity.url
    if doc_url and doc_url != (f"file://{doc_path}" if doc_path else None):
        out["url"] = doc_url
    if identity.label is not None:
        out["document_label"] = identity.label
    if identity.label_source is not None:
        out["label_source"] = identity.label_source
    # Provenance is a fact about the file, stated once beside the url; absent
    # unless --git-provenance got an answer for the indexed snapshot.
    if doc.get("git"):
        out["git"] = doc["git"]
    out["score_kind"] = doc["score_kind"]
    out["hits"] = hits
    if passages := doc.get("_supporting_passages"):
        out["supporting_passages"] = passages
    return out


__all__ = ["V1_SCORE_KIND", "build_locator", "build_search_payload"]
