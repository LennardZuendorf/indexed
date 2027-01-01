"""Rank search passages and render the human result view."""

from itertools import groupby, islice
from pathlib import PureWindowsPath
from typing import Any, Dict, List, NotRequired, TypedDict

from ...utils.console import console, render_user_text
from ...utils.components import print_error, print_warning
from .search_view import (
    Glyphs,
    HitView,
    expand_command,
    glyphs,
    hit_reference,
    print_heading,
    print_hits,
    print_next,
    relative_location,
    rerun_command,
)
from indexed.core.result_identity import (
    ResultIdentity,
    display_path,
    is_identity_text,
    is_local_location,
    result_identity,
    strip_control,
)
from indexed.protocols.results import SupportingPassage
from indexed.utils.git_meta import (
    filter_skip_message,
    line_blame_skip_message,
    provenance_skip_message,
    rerank_skip_message,
)
from indexed.utils.provenance import build_locator, chunk_parts, strip_context_prefix
from indexed.utils.relevance import HIGHER_IS_BETTER, V1_SCORE_KIND, unified_relevance


_MARKDOWN = (".md", ".markdown", ".mdx")


class ChunkInfo(TypedDict):
    collection: str
    doc_id: str
    path: str
    chunk: Dict[str, Any]
    score: NotRequired[Any]
    # The document's own url (may be relative) and its full text when the search
    # carried it — both feed the shared identity projection (#109).
    url: NotRequired[str]
    text: NotRequired[str]
    # The collection's reader base URL, when the search layer resolved one.
    source_url: NotRequired[str]
    # The document's best-matched-chunk heading, so every chunk of one document
    # carries one label; previews stay chunk-specific (#109).
    heading: NotRequired[str]
    # The checkout version searched; a reference without it reads as stale.
    generation: NotRequired[str | None]
    # Document-level git provenance (v2 files collections + --git-provenance
    # only); absent means the field is not part of the output at all.
    git: NotRequired[Dict[str, Any]]
    exact_match: NotRequired[bool]


def _source_path(raw_path: Any, url: Any) -> str:
    """The location to show for a document: a ``file://`` url beats its store path.

    v1 stores ``path`` as the on-disk document JSON (``<collection>/documents/
    <id>.json``) while ``url`` is the real ``file://`` source — showing the store
    path as a location would name a file the user cannot open. The rule lives in
    the shared projection so the MCP payload cannot drift from the CLI.
    """
    return display_path(raw_path, url) or ""


def _heading_from_chunk(chunk: Any) -> str | None:
    """The deepest non-empty heading a chunk recorded, if any.

    Mirrors ``utils.provenance.build_locator``: a converter can emit blanks
    (``headings: [""]`` is real output), so an empty heading is no heading.
    """
    if not isinstance(chunk, dict):
        return None
    content = chunk.get("content")
    if not isinstance(content, dict):
        return None
    metadata = content.get("metadata")
    if not isinstance(metadata, dict):
        return None
    values = metadata.get("headings")
    if not isinstance(values, list):
        return None
    for value in reversed(values):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _identity(chunk_info: ChunkInfo) -> ResultIdentity:
    """The one identity projection the card, the list and the payload share."""
    return result_identity(
        document_id=chunk_info["doc_id"],
        heading=chunk_info.get("heading"),
        text=chunk_info.get("text"),
        url=chunk_info.get("url"),
        path=chunk_info.get("path"),
        base_url=chunk_info.get("source_url"),
    )


def _location(identity: ResultIdentity) -> str | None:
    """Show file locations as paths and mark an unresolved relative URL."""
    url, path = identity.url, identity.path
    if url and not is_local_location(url):
        return url if identity.resolved else f"{url} (relative)"
    if path or url:
        return path or url
    return None


def _git_label(git: Dict[str, Any]) -> str:
    """``<short> <author> <date> <subject>`` — one line for the detail card."""
    parts = [
        str(git.get("short") or ""),
        str(git.get("author") or ""),
        str(git.get("committedAt") or "")[:10],
        str(git.get("subject") or ""),
    ]
    return " ".join(part for part in parts if part)


def _is_content_free(chunk_info: ChunkInfo) -> bool:
    """True when a chunk's text is empty, or is just its document's identity
    (a title/filename chunk) — useless as the highlighted excerpt (UX finding
    M1). Every document carries a ``chunk_number 0`` whose text is only the
    filename, which for NL queries often out-scores real content.

    The comparison is the shared projection rule (``is_identity_text``), so the
    human view and the machine payload cannot drift: what the payload refuses to
    call a hit, the cards refuse to highlight.

    Content that's missing entirely (no ``content`` key, ``content`` isn't a
    dict, or no ``indexedData`` key at all) is treated as NOT content-free —
    there's nothing to compare, so top-result selection stays exactly
    ``all_chunks[0]``, unchanged from before this fix. But content that IS
    present and is empty, or equals the doc id / path / basename, IS
    content-free.
    """
    return _chunk_is_content_free(
        chunk_info["chunk"],
        document_id=chunk_info["doc_id"],
        path=chunk_info.get("path"),
    )


def _chunk_is_content_free(chunk: Any, *, document_id: str, path: Any) -> bool:
    """The same verdict for a raw ``matchedChunks`` entry.

    ``_ranked_hits`` chooses a document's one row from the raw payload, before
    a ``ChunkInfo`` exists, so the rule lives on the chunk and both callers
    share it — one definition of "this chunk only says the document's name".
    """
    if not isinstance(chunk, dict):
        return False
    obj = chunk.get("content")
    if not isinstance(obj, dict):
        return False
    raw = obj.get("indexedData")
    if raw is None:
        return False
    if not str(raw).strip():
        return True
    return is_identity_text(raw, document_id=document_id, path=path)


def _print_collection_errors(failed: List[tuple[str, Any]]) -> None:
    """Surface a per-collection search failure instead of silently skipping it.

    Mirrors the MCP-side fix (``mcp/formatting.py``): a failed collection must
    reach the user as "index failed", not vanish via a bare ``continue``
    (foundation/6 E10, CLI twin of the same bug).
    """
    for collection_name, error in failed:
        # No `escape()`: `print_error` renders through a `rich.text.Text` sink,
        # which is literal by construction (never markup-parsed), so a
        # bracket-bearing collection name or error string prints verbatim.
        # Escaping first would leak the backslash into the output.
        print_error(f"Collection '{collection_name!s}' failed: {error!s}")


def _git_option_skips(
    results: Dict[str, Any], key: str
) -> List[tuple[str, Dict[str, Any]]]:
    """Collections that requested a git option (``key``) which was NOT applied.

    Retrieval and the v1 facade mark them with ``gitFilter``/``gitRerank``; a
    skipped option must be announced, never rendered as applied (#279 review,
    #144).
    """
    skips: List[tuple[str, Dict[str, Any]]] = []
    for collection_name, collection_results in results.items():
        if not isinstance(collection_results, dict):
            continue
        status = collection_results.get(key)
        if isinstance(status, dict) and status.get("applied") is False:
            skips.append((collection_name, status))
    return skips


def _print_git_option_skips(
    skips: List[tuple[str, Dict[str, Any]]], message: Any
) -> None:
    """Warn per collection, naming it and why the option had no effect."""
    for collection_name, status in skips:
        print_warning(f"Collection '{collection_name!s}': {message(status)}")


def _freshness_verdicts(results: Dict[str, Any]) -> List[tuple[str, Dict[str, Any]]]:
    """Per-collection freshness advisory, present only when ``--freshness`` ran.

    The facade attaches it to each collection result, so this is the same
    verdict (and the same ``summary`` words) `index inspect` prints.
    """
    verdicts: List[tuple[str, Dict[str, Any]]] = []
    for collection_name, collection_results in results.items():
        if not isinstance(collection_results, dict):
            continue
        verdict = collection_results.get("freshness")
        if isinstance(verdict, dict):
            verdicts.append((collection_name, verdict))
    return verdicts


def _print_freshness_advisories(verdicts: List[tuple[str, Dict[str, Any]]]) -> None:
    """Dim for fresh, a warning for stale/unknown — never a silent stale index."""
    for collection_name, verdict in verdicts:
        summary = str(verdict.get("summary") or verdict.get("status") or "")
        if verdict.get("status") == "fresh":
            console.print(
                render_user_text(
                    strip_control(f"{collection_name}: {summary}"),
                    style="dim",
                    target=console,
                )
            )
        else:
            print_warning(f"{collection_name}: {summary}")


def _advisories(results: Dict[str, Any]) -> None:
    failed_collections = [
        (name, data["error"]) for name, data in results.items() if "error" in data
    ]
    if failed_collections:
        _print_collection_errors(failed_collections)
        console.print()

    for key, message in (
        ("gitFilter", filter_skip_message),
        ("gitRerank", rerank_skip_message),
        ("gitProvenance", provenance_skip_message),
        ("gitLineBlame", line_blame_skip_message),
    ):
        skips = _git_option_skips(results, key)
        if skips:
            _print_git_option_skips(skips, message)
            console.print()

    for collection, data in results.items():
        reason = data.get("rankingStages", {}).get("rerank", {}).get("reason")
        if reason == "unavailable":
            print_warning(f"The cross-encoder is unavailable for {collection}.")
        elif reason == "unusable_scores":
            print_warning(
                f"The cross-encoder returned unusable scores for {collection}."
            )

    freshness_verdicts = _freshness_verdicts(results)
    if freshness_verdicts:
        _print_freshness_advisories(freshness_verdicts)
        console.print()


def _row_chunk(
    chunks: Any, kind: str, *, document_id: str, path: Any, content_only: bool
) -> Dict[str, Any]:
    """The chunk that speaks for its document in a one-row-per-document view.

    Every document carries an identity chunk — ``chunk 0``, whose text is only
    its file path — and on a natural-language query that chunk often
    out-scores every real passage. Letting it be the document's row reports a
    *name* match as if it were the document's best answer, and it ranks the
    document by that number: measured on the dogfood scope, one document
    showed ``rel 0.8162`` in the compact list while its best passage sat at
    ``0.5611`` and the payload ordered the identity chunk last (#427).

    ``content_only`` (the one-row views) therefore chooses among the chunks
    that say something. A document whose only match *is* its name keeps that
    chunk, so a filename search still returns it — the row is honest about
    being the name match, it is only never allowed to outrank content.
    """
    if not isinstance(chunks, list):
        return {}
    ordered = chunks
    if content_only:
        content = [
            chunk
            for chunk in chunks
            if not _chunk_is_content_free(chunk, document_id=document_id, path=path)
        ]
        if content:
            ordered = content
    return max(
        ordered,
        key=lambda chunk: _relevance(
            chunk.get("score") if isinstance(chunk, dict) else None, kind
        ),
        default={},
    )


def _documents_by_relevance(
    hits: list[ChunkInfo], results: Dict[str, Any]
) -> list[ChunkInfo]:
    """Order each collection's document rows by the relevance they print.

    The engine admits a document under its best-scoring *chunk*, identity chunk
    included — measured on the dogfood scope it listed the name match first —
    so keeping its order prints a ranked list whose rank 1 is not its most
    relevant row. #427 fixed that inside one document's hits; between documents
    the row's own relevance has to decide.

    Collections keep their order and stay contiguous: the no-content view caps
    ``--limit`` per collection with a downstream ``groupby``. The sort is stable,
    so equal relevance keeps the engine's order.
    """
    by_collection: Dict[str, list[ChunkInfo]] = {}
    for hit in hits:
        by_collection.setdefault(hit["collection"], []).append(hit)
    ordered: list[ChunkInfo] = []
    for collection, rows in by_collection.items():
        kind = _score_kind(results[collection])
        rows.sort(
            key=lambda hit: (
                hit.get("exact_match", False),
                _relevance(hit.get("score"), kind),
            ),
            reverse=True,
        )
        ordered.extend(rows)
    return ordered


def _ranked_hits(
    results: Dict[str, Any],
    *,
    documents: bool,
    admitted: dict[tuple[str, str], set[int | None]] | None = None,
) -> list[ChunkInfo]:
    hits: list[ChunkInfo] = []
    for name, source in results.items():
        if "error" in source:
            continue
        kind = _score_kind(source)
        for doc in source.get("results", []):
            chunks = doc.get("matchedChunks") or doc.get("matched_chunks") or []
            doc_id = doc.get("id") or ""
            if admitted is not None:
                allowed = admitted.get((name, doc_id), set())
                chunks = [
                    chunk for chunk in chunks if chunk.get("chunkNumber") in allowed
                ]
                if not chunks:
                    continue
            path = _source_path(doc.get("path"), doc.get("url"))
            best = _row_chunk(
                chunks,
                kind,
                document_id=doc_id,
                path=path,
                content_only=documents,
            )
            heading = _heading_from_chunk(best) or ""
            for chunk in [best] if documents else chunks:
                hits.append(
                    ChunkInfo(
                        collection=name,
                        doc_id=doc_id,
                        path=path,
                        chunk=chunk,
                        url=doc.get("url") or "",
                        text=doc.get("text") or "",
                        source_url=source.get("sourceUrl") or "",
                        heading=heading,
                        generation=source.get("generation"),
                        git=doc.get("git") or {},
                        exact_match=bool(doc.get("exactMatch")),
                        score=doc.get("score", chunk.get("score"))
                        if documents
                        else chunk.get("score"),
                    )
                )
    if documents:
        return _documents_by_relevance(hits, results)
    hits.sort(
        key=lambda hit: (
            hit.get("exact_match", False),
            _relevance(hit.get("score"), _score_kind(results[hit["collection"]])),
        ),
        reverse=True,
    )
    # A name match is a real hit (#427): drop a document's identity chunk only
    # because the document has passages of its own to show. A document whose
    # only match *is* its name must still get a row — deleting it removes a
    # document the payload returned, and the heading then counts fewer hits
    # than `--json` and lists fewer rows than `--compact`. The kept row stays
    # where its own relevance puts it among the rows this view prints.
    content = [hit for hit in hits if not _is_content_free(hit)]
    if not content:
        return hits
    seen = {(hit["collection"], hit["doc_id"]) for hit in content}
    kept: list[ChunkInfo] = []
    for hit in hits:
        if _is_content_free(hit):
            key = (hit["collection"], hit["doc_id"])
            if key in seen:
                continue
            seen.add(key)
        kept.append(hit)
    return kept


def quota_filled(results: Dict[str, Any], cap: int) -> bool:
    """Whether any collection came back holding at least ``cap`` documents.

    ``--limit`` caps the *fetch* at ``cap`` documents per collection, so a
    collection sitting on the cap is the only evidence the cap may have bit. This
    is a fact about the fetch, so it must be judged on the payload the engine
    returned — not on one the relevance floor has since trimmed.
    """
    if cap <= 0:
        return False
    counts = [
        len(source.get("results") or [])
        for source in results.values()
        if isinstance(source, dict) and "error" not in source
    ]
    return any(count >= cap for count in counts)


def cap_note(cap: int) -> str:
    """The dim heading detail that names the fetch cap, or ``""`` for no cap."""
    if cap <= 0:
        return ""
    return f"top {cap} per collection, more may match"


def _quota_detail(results: Dict[str, Any], cap: int) -> str:
    """Name the per-collection cap when it may have cut a collection's answer.

    ``--limit`` caps the *fetch* at ``cap`` documents per collection, so the size
    of the returned payload is not the number of documents that matched: on the
    dogfood scope one query printed ``9``, ``22``, ``62`` and ``68 documents`` at
    ``--limit 3/10/50/500``. A heading that prints the capped size alone reads as
    the whole answer, which ``docs/spec/concepts/output-formats.md`` forbids. A
    collection holding exactly ``cap`` documents is the only evidence the cap may
    have bit, and it is stated as the cap — never as a total we cannot know.

    Callers that watched the fetch itself pass ``capped`` to
    :func:`format_search_results` instead; this derivation remains truthful for
    direct callers that cannot.
    """
    return cap_note(cap) if quota_filled(results, cap) else ""


def _score_kind(source: dict, *, label_v1: bool = False) -> str:
    kind = source.get("scoreKind")
    if label_v1 and kind in (None, V1_SCORE_KIND):
        return V1_SCORE_KIND
    return kind if kind in HIGHER_IS_BETTER else ""


def _relevance(score: Any, kind: str) -> float:
    return (
        unified_relevance(score, kind)
        if isinstance(score, (int, float))
        else float("-inf")
    )


def _raw_score(score: Any, kind: str) -> str:
    value = f"{score:.4f}" if isinstance(score, float) else str(score)
    return strip_control(f"{value} ({kind})" if kind else value)


def _hit_view(
    hit: ChunkInfo,
    *,
    show_content: bool,
    verbose: bool,
    kind: str,
    root: str | None,
    look: Glyphs,
) -> HitView:
    """Project one ranked hit onto the rows the view draws."""
    raw, meta = chunk_parts(hit["chunk"])
    identity = _identity(hit)
    # Stripped like the passage, so a repeated heading row still compares equal.
    headings = [
        cleaned
        for heading in meta.get("headings") or []
        if isinstance(heading, str) and (cleaned := strip_control(heading).strip())
    ]
    name = identity.label or hit["doc_id"] or "Unknown"
    if identity.path and (not identity.url or is_local_location(identity.url)):
        name = PureWindowsPath(identity.path).name or name
    title = f" {look.path} ".join(headings) or name

    place = [hit["collection"]]
    comment = meta.get("commentUrl")
    address = meta.get("file_path") or _location(identity)
    if isinstance(comment, str) and comment:
        place.append(comment)
    elif isinstance(address, str) and address:
        place.append(address if verbose else relative_location(address, root))
    locator = build_locator(meta, hit.get("url", ""))
    if locator.get("kind") == "line_span":
        place.append(
            f"L{locator.get('start_line')}{look.dash}{locator.get('end_line')}"
        )
    elif locator.get("kind") == "page":
        place.append(f"page {locator.get('page')}")

    passage = None
    if show_content:
        passage = strip_control(
            strip_context_prefix(raw, meta), keep_newlines=True
        ).strip()
        first_line, _, remainder = passage.partition("\n")
        if headings and first_line.lstrip("# ") in (
            headings[-1],
            " > ".join(headings),
            " › ".join(headings),
        ):
            passage = remainder.lstrip("\n")
        if _is_content_free(hit):
            passage = (
                f"Matched by document name {look.dash} "
                "no passage of this document contained the query."
            )
        elif not raw.strip():
            passage = "(no matched text)"

    score = hit.get("score")
    details: list[str] = []
    if verbose and score is not None:
        details.append(f"Score {_raw_score(score, kind)}")
    if verbose:
        details.append(f"Document {hit['doc_id']}")
        if match_id := hit["chunk"].get("id"):
            details.append(f"Match ID {match_id}")
    if show_content or verbose:
        if git := hit.get("git"):
            details.append(f"Last commit {_git_label(git)}")
        blame = hit["chunk"].get("git")
        if isinstance(blame, dict):
            commit = "uncommitted" if blame.get("uncommitted") else _git_label(blame)
            span = (
                f" (lines {blame['startLine']}-{blame['endLine']})"
                if blame.get("startLine") and blame.get("endLine")
                else ""
            )
            details.append(f"Lines commit {commit}{span}")

    return HitView(
        title=strip_control(title),
        meta=[strip_control(part) for part in place],
        relevance=_relevance(score, kind) if isinstance(score, (int, float)) else None,
        passage=passage,
        prose=not isinstance(meta.get("start_line"), int)
        and any(
            str(source).split("#")[0].lower().endswith(_MARKDOWN)
            for source in (address, identity.url, identity.path, hit["doc_id"])
            if source
        ),
        details=[strip_control(detail) for detail in details],
    )


def format_search_results(
    query: str,
    results: Dict[str, Any],
    limit: int = 5,
    show_content: bool = True,
    verbose: bool = False,
    *,
    local_store: bool = False,
    abstained: bool = False,
    capped: bool | None = None,
    elapsed: float | None = None,
    source_roots: Dict[str, str] | None = None,
    rerun: List[str] | None = None,
    offer_browse: bool = False,
    evidence_payload: Dict[str, Any] | None = None,
) -> List[ChunkInfo]:
    """Render the ranked passages, or a list of documents when content is hidden.

    ``capped`` is the caller's verdict on the *fetch* the payload came from
    (``quota_filled``): ``True``/``False`` state it, ``None`` derives it from the
    payload for callers that never saw the fetch. Returns the hits shown;
    ``offer_browse`` adds the hint to browse them.
    """
    _advisories(results)
    supporting: dict[tuple[str, str], list[SupportingPassage]] = {}
    admitted = None
    if evidence_payload is not None:
        admitted = {
            (doc["collection"], doc["id"]): {hit.get("chunk") for hit in doc["hits"]}
            for doc in evidence_payload["documents"]
        }
        supporting = {
            (doc["collection"], doc["id"]): doc["supporting_passages"]
            for doc in evidence_payload["documents"]
            if doc.get("supporting_passages")
        }
        budget = evidence_payload["evidence"]
        if budget["status"] == "metadata_exceeds_budget":
            print_warning("The response byte limit cannot fit the search metadata.")
            return []
        if budget["status"] == "truncated":
            print_warning(
                f"The response byte limit omitted {budget['omitted_hits']} matches "
                f"and {budget['omitted_passages']} supporting passages."
            )
    hits = _ranked_hits(results, documents=not show_content, admitted=admitted)
    if not hits:
        if (
            not abstained
            and not (evidence_payload and evidence_payload["evidence"]["omitted_hits"])
            and not any("error" in data for data in results.values())
        ):
            print_warning(
                f'No results found for "{query}". Try broadening your search terms or checking collection contents.'
            )
        return []
    if show_content:
        selected = hits[:limit]
    else:
        selected = [
            hit
            for _, group in groupby(hits, key=lambda row: row["collection"])
            for hit in islice(group, max(limit, 0))
        ]
    count = len(hits)
    names = [name for name, data in results.items() if "error" not in data]
    noun = "hit" if show_content else "document"
    total = f"{count} {noun}{'s' if count != 1 else ''}"
    if len(selected) != count:
        total = f"{len(selected)} of {total}"
    if capped is None:
        note = _quota_detail(results, limit)
    else:
        note = cap_note(limit) if capped else ""
    facts = [
        ", ".join(names) if len(names) <= 3 else f"{len(names)} collections",
        total,
        *([note] if note else []),
        *([f"{elapsed:.1f}s"] if elapsed is not None else []),
    ]
    print_heading(console, query, facts)
    if not selected:
        return []
    look = glyphs(console)
    views = []
    for hit in selected:
        view = _hit_view(
            hit,
            show_content=show_content,
            verbose=verbose,
            kind=_score_kind(results[hit["collection"]], label_v1=verbose),
            root=(source_roots or {}).get(hit["collection"]),
            look=look,
        )
        if show_content:
            view.supporting_passages = supporting.pop(
                (hit["collection"], hit["doc_id"]), []
            )
        views.append(view)
    print_hits(
        console,
        views,
        query,
        verbose=verbose,
    )
    command = None
    if show_content and (token := hit_reference(selected[0])):
        command = expand_command(token, local_store=local_store)
    cut = bool(note) or len(selected) != count
    more = limit * 2 if cut and limit > 0 else None
    # The wider search is a command, not a bare flag: when it cannot share the
    # Next line with the expand command it has to stand in for it, because an
    # orphan `-l 6` reads as an argument to the command above (and `expand`
    # takes no -l).
    flags = rerun if rerun is not None else [] if show_content else ["--compact"]
    wider = rerun_command(query, flags, more, local_store=local_store) if more else None
    if more and not command:
        command = wider
        wider, more = None, None
    print_next(console, command, more, browse=offer_browse, wider=wider)
    return selected


def format_search_results_compact(
    query: str,
    results: Dict[str, Any],
    limit: int = 10,
    *,
    local_store: bool = False,
    verbose: bool = False,
    abstained: bool = False,
    capped: bool | None = None,
) -> None:
    """List matching documents without passage excerpts."""
    format_search_results(
        query,
        results,
        limit,
        show_content=False,
        verbose=verbose,
        local_store=local_store,
        abstained=abstained,
        capped=capped,
    )
