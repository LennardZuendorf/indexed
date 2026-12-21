"""Rank search passages and render the human result grid."""

import shlex
from itertools import groupby, islice
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, NotRequired, TypedDict

from rich.cells import cell_len
from rich.text import Text

from ...utils.console import can_encode, console, render_user_text
from ...utils.components.theme import graphics_style, locator_heading
from ...utils.components import print_error, print_warning
from indexed.protocols.reference import reference_for_chunk
from indexed.core.result_identity import (
    ResultIdentity,
    display_path,
    is_identity_text,
    is_local_location,
    preview,
    result_identity,
    strip_control,
)
from indexed.utils.git_meta import (
    filter_skip_message,
    line_blame_skip_message,
    provenance_skip_message,
    rerank_skip_message,
)
from indexed.utils.provenance import build_locator, chunk_parts, strip_context_prefix
from indexed.utils.relevance import HIGHER_IS_BETTER, V1_SCORE_KIND, unified_relevance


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
    # Document-level git provenance (v2 files collections + --git-provenance
    # only); absent means the field is not part of the output at all.
    git: NotRequired[Dict[str, Any]]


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


def _display_location(location: str, *, verbose: bool) -> str:
    path = Path(location)
    if not verbose and path.is_absolute() and ".." not in path.parts:
        cwd = Path.cwd()
        if path.is_relative_to(cwd):
            return str(path.relative_to(cwd))
    return location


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
        rows.sort(key=lambda hit: _relevance(hit.get("score"), kind), reverse=True)
        ordered.extend(rows)
    return ordered


def _ranked_hits(results: Dict[str, Any], *, documents: bool) -> list[ChunkInfo]:
    hits: list[ChunkInfo] = []
    for name, source in results.items():
        if "error" in source:
            continue
        kind = _score_kind(source)
        for doc in source.get("results", []):
            chunks = doc.get("matchedChunks") or doc.get("matched_chunks") or []
            doc_id = doc.get("id") or ""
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
                        git=doc.get("git") or {},
                        score=doc.get("score", chunk.get("score"))
                        if documents
                        else chunk.get("score"),
                    )
                )
    if documents:
        return _documents_by_relevance(hits, results)
    hits.sort(
        key=lambda hit: _relevance(
            hit.get("score"), _score_kind(results[hit["collection"]])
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


def _hit_details(
    hit: ChunkInfo, *, first: bool, show_content: bool, verbose: bool, kind: str
) -> list[Text]:
    raw, meta = chunk_parts(hit["chunk"])
    identity = _identity(hit)
    location = _location(identity)
    locator = build_locator(meta, hit.get("url", ""))
    headings = locator.get("headings", [])
    parts = []
    if locator.get("kind") == "line_span":
        dash = "–" if can_encode(console, "–") else "-"
        parts.append(f"L{locator.get('start_line')}{dash}{locator.get('end_line')}")
    elif locator.get("kind") == "page":
        parts.append(f"page {locator.get('page')}")
    elif locator.get("kind") == "headings":
        separator = " › " if can_encode(console, "›") else " > "
        parts.append(separator.join(headings))
    comment = meta.get("commentUrl")
    if isinstance(comment, str) and comment:
        parts.insert(0, comment)
    else:
        address = meta.get("file_path") or location
        if isinstance(address, str) and address:
            parts.append(_display_location(address, verbose=verbose))
    rows = [Text(strip_control(part), style="dim") for part in parts]
    if show_content:
        passage = strip_control(
            strip_context_prefix(raw, meta), keep_newlines=True
        ).strip()
        first_line, _, remainder = passage.partition("\n")
        if headings and first_line in (
            headings[-1],
            " > ".join(headings),
            " › ".join(headings),
        ):
            passage = remainder.lstrip("\n")
        if _is_content_free(hit):
            passage = "Matched by document name — no passage of this document contained the query."
        elif not first:
            passage = preview(passage) or ""
        elif len(passage) > 1500:
            passage = passage[:1500] + "..."
        if passage or not raw.strip():
            rows.append(Text(passage or "(no matched text)"))
    score = hit.get("score")
    if verbose and show_content and score is not None:
        rows.append(Text(f"Score {_raw_score(score, kind)}", style="dim"))
    if verbose:
        rows.append(Text(strip_control(f"Document {hit['doc_id']}"), style="dim"))
        if match_id := hit["chunk"].get("id"):
            rows.append(Text(strip_control(f"Match ID {match_id}"), style="dim"))
    if git := hit.get("git"):
        rows.append(Text(strip_control(f"Last commit {_git_label(git)}"), style="dim"))
    blame = hit["chunk"].get("git")
    if isinstance(blame, dict):
        commit = "uncommitted" if blame.get("uncommitted") else _git_label(blame)
        span = (
            f" (lines {blame['startLine']}-{blame['endLine']})"
            if blame.get("startLine") and blame.get("endLine")
            else ""
        )
        rows.append(Text(strip_control(f"Lines commit {commit}{span}"), style="dim"))
    return rows


def _render_grid(
    hits: list[ChunkInfo], results: dict, *, show_content: bool, verbose: bool
) -> None:
    """Render the ranked rows: one comparable number, plus the raw score on demand.

    The default view prints exactly one number per hit — the unified relevance
    the floor and the meter already use. The raw engine score is a second
    number on a *different* scale and is only honest when it carries that
    scale's name, so it waits for ``--verbose`` (#429): on a ``v1`` collection
    a hit reads ``rel 0.0735`` beside ``Score 1.8529``, where the second number
    is a squared-L2 *distance* on a higher-is-worse scale. Users picked the
    wrong row by reading it.
    """
    unicode = can_encode(console, "⌜⌟⣿⣀")
    filled, empty = ("⣿", "⣀") if unicode else ("#", "-")
    rank_width = len(str(len(hits)))
    inset = rank_width + 5
    score_cells: list[tuple[Text, str, int | None]] = []
    for hit in hits:
        kind = _score_kind(results[hit["collection"]], label_v1=verbose)
        score = hit.get("score")
        raw = Text()
        if verbose and not show_content and score is not None:
            raw = render_user_text(
                f"Score {_raw_score(score, kind)}", style="dim", target=console
            )
        if isinstance(score, (int, float)):
            relevance = _relevance(score, kind)
            label = f"rel {relevance:.4f}"
            score_cells.append((raw, label, round(8 * max(0, min(1, relevance)))))
        else:
            score_cells.append((raw, "rel n/a", None))
    raw_width = max(raw.cell_len for raw, _, _ in score_cells)
    raw_column = raw_width + 2 if raw_width else 0
    label_width = max(cell_len(label) for _, label, _ in score_cells)
    width = console.width
    line_width = max(1, width - inset)
    score_width = raw_column + label_width + 10
    wide = line_width - score_width - 2 >= 26
    if score_width > line_width:
        raw_column = 0
    name_width = line_width - score_width - 2 if wide else line_width
    for rank, (hit, (raw, label, fill)) in enumerate(zip(hits, score_cells), 1):
        first = rank == 1
        if first and show_content:
            console.print(Text("⌜" if unicode else "+", style="dim"))
        identity = _identity(hit)
        name = identity.label or hit["doc_id"] or "Unknown"
        if identity.path and (not identity.url or is_local_location(identity.url)):
            name = PureWindowsPath(identity.path).name or name
        title = render_user_text(
            strip_control(f"{hit['collection']} / {name}"), style="bold", target=console
        )
        score_cell = Text()
        if raw_column:
            score_cell.append_text(raw)
            score_cell.append(" " * (raw_column - raw.cell_len))
        score_cell.append(label.ljust(label_width) + "  ", style="dim")
        if fill is not None:
            score_cell.append(filled * fill, style=graphics_style(console))
            score_cell.append(empty * (8 - fill), style="dim")
        for index, part in enumerate(title.wrap(console, name_width, overflow="fold")):
            prefix = f"   {rank:>{rank_width}}  " if index == 0 else " " * inset
            line = Text(prefix) + part
            if wide and index == 0:
                line.append(" " * (name_width - part.cell_len + 2))
                line.append_text(score_cell)
            console.print(line)
        if not wide:
            score_rows = [score_cell, raw] if raw and not raw_column else [score_cell]
            for row in score_rows:
                for part in row.wrap(console, line_width, overflow="fold"):
                    console.print(Text(" " * inset) + part)
        if not show_content and not verbose:
            continue
        for detail in _hit_details(
            hit,
            first=first,
            show_content=show_content,
            verbose=verbose,
            kind=_score_kind(results[hit["collection"]], label_v1=verbose),
        ):
            detail = render_user_text(
                detail.plain, style=str(detail.style), target=console
            )
            for part in detail.wrap(console, line_width, overflow="fold"):
                console.print(Text(" " * inset) + part)
        if first and show_content:
            console.print(Text("⌟" if unicode else "+", style="dim"), justify="right")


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
) -> None:
    """Render the ranked passages, or a list of documents when content is hidden.

    ``capped`` is the caller's verdict on the *fetch* the payload came from
    (``quota_filled``): ``True``/``False`` state it, ``None`` derives it from the
    payload for callers that never saw the fetch.
    """
    _advisories(results)
    hits = _ranked_hits(results, documents=not show_content)
    if not hits:
        if not abstained and not any("error" in data for data in results.values()):
            print_warning(
                f'No results found for "{query}". Try broadening your search terms or checking collection contents.'
            )
        return
    if show_content:
        selected = hits[:limit]
    else:
        selected = [
            hit
            for _, group in groupby(hits, key=lambda row: row["collection"])
            for hit in islice(group, max(limit, 0))
        ]
    count = len(hits)
    scope = len({hit["collection"] for hit in hits})
    noun = "hit" if show_content else "document"
    heading = f"{count} {noun}{'s' if count != 1 else ''} across {scope} collection{'s' if scope != 1 else ''}"
    if len(selected) != count:
        heading = f"{len(selected)} of {heading}"
    if capped is None:
        detail = _quota_detail(results, limit)
    else:
        detail = cap_note(limit) if capped else ""
    console.print(locator_heading(heading, detail, target=console))
    if not selected:
        return
    _render_grid(selected, results, show_content=show_content, verbose=verbose)
    if not show_content:
        return
    first = selected[0]
    raw, _ = chunk_parts(first["chunk"])
    token = reference_for_chunk(
        first["collection"], first["doc_id"], first["chunk"].get("chunkNumber"), raw
    )
    if token:
        command = [
            "indexed",
            *(["--local"] if local_store else []),
            "index",
            "expand",
            token,
        ]
        console.print(Text("Expand hit 1", style="dim"))
        console.print(Text(shlex.join(command)), soft_wrap=True)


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
