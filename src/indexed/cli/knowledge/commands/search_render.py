"""Rendering helpers for the search command.

Extracted from ``search.py`` (thin command, fat service): the command parses
args, runs the search, and delegates all result formatting here. These helpers
own the card-based display of search results, including the Foundation markup
escaping (foundation/6c bug E2) and per-collection failure surfacing
(foundation/6 E10, CLI twin of the MCP formatting bug).
"""

from typing import Any, Dict, List, NotRequired, TypedDict

# Raw Panel needed — free-text excerpt content doesn't fit card components
from rich.panel import Panel
from rich.markup import escape

from ...utils.console import console
from ...utils.components.theme import get_heading_style, get_accent_style
from ...utils.components import (
    create_summary,
    create_detail_card,
    get_card_border_style,
    get_card_padding,
    get_secondary_style,
    get_dim_style,
    print_error,
    print_warning,
)
from ...utils.components.theme import get_detail_card_width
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
from indexed.utils.provenance import strip_context_prefix
from indexed.utils.relevance import HIGHER_IS_BETTER, unified_relevance


class ChunkInfo(TypedDict):
    collection: str
    doc_id: str
    path: str
    chunk: Dict[str, Any]
    chunk_index: int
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


def _chunk_content(chunk_info: ChunkInfo) -> Dict[str, Any]:
    """A matched chunk's ``content`` block as a dict (never anything else)."""
    content = chunk_info["chunk"].get("content")
    return content if isinstance(content, dict) else {}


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


def _best_chunk_heading(chunks: Any) -> str | None:
    """The heading of a document's best-scoring matched chunk, if any."""
    if not isinstance(chunks, list):
        return None
    best: Any = None
    best_score = float("-inf")
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        score = chunk.get("score")
        value = (
            float(score)
            if isinstance(score, (int, float)) and not isinstance(score, bool)
            else float("-inf")
        )
        if best is None or value > best_score:
            best, best_score = chunk, value
    return _heading_from_chunk(best)


def _chunk_heading(chunk_info: ChunkInfo) -> str | None:
    """The deepest non-empty heading the matched chunk recorded, if any."""
    return _heading_from_chunk(chunk_info["chunk"])


def _chunk_text(chunk_info: ChunkInfo) -> str | None:
    """The matched chunk's text with its code context prefix removed."""
    content = _chunk_content(chunk_info)
    raw = content.get("indexedData")
    if not isinstance(raw, str):
        return None
    metadata = content.get("metadata")
    return strip_context_prefix(raw, metadata if isinstance(metadata, dict) else {})


def _identity(chunk_info: ChunkInfo) -> ResultIdentity:
    """The one identity projection the card, the list and the payload share."""
    return result_identity(
        document_id=chunk_info["doc_id"],
        heading=chunk_info.get("heading") or _chunk_heading(chunk_info),
        text=chunk_info.get("text"),
        url=chunk_info.get("url"),
        path=chunk_info.get("path"),
        base_url=chunk_info.get("source_url"),
    )


def _doc_identity(doc: Dict[str, Any], source_url: Any) -> ResultIdentity:
    """The identity of a document listed without a matched-chunk card.

    The list-only views (``--compact``, ``--no-content``) still have to name a
    hit; they use the same projection as the card, taking the heading from the
    document's best matched chunk when it carried one.
    """
    chunks = doc.get("matchedChunks") or doc.get("matched_chunks") or []
    doc_url = doc.get("url")
    return result_identity(
        document_id=doc.get("id"),
        heading=_best_chunk_heading(chunks),
        text=doc.get("text"),
        url=doc_url,
        path=_source_path(doc.get("path"), doc_url),
        base_url=source_url,
    )


def _doc_label(doc: Dict[str, Any], source_url: Any) -> str:
    """The name a document row prints — the label, else the raw id (never blank)."""
    identity = _doc_identity(doc, source_url)
    return identity.label or str(doc.get("id", "Unknown"))


def _location_row(identity: ResultIdentity) -> tuple[str, str] | None:
    """``("Path", …)`` or ``("URL", …)`` — never an invented absolute link.

    A local location (a ``file://`` url, an absolute/Windows path) collapses to
    the path row; a web address keeps its url, and a relative url the projection
    could not resolve keeps its value and says so.
    """
    url, path = identity.url, identity.path
    if url and not is_local_location(url):
        return ("URL", url if identity.resolved else f"{url} (relative)")
    if path or url:
        return ("Path", path or url or "")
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
    obj = chunk_info["chunk"].get("content")
    if not isinstance(obj, dict):
        return False
    raw = obj.get("indexedData")
    if raw is None:
        return False
    if not str(raw).strip():
        return True
    return is_identity_text(
        raw,
        document_id=chunk_info["doc_id"],
        path=chunk_info.get("path"),
    )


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
                f"[{get_dim_style()}]{escape(collection_name)}: {escape(summary)}"
                f"[/{get_dim_style()}]"
            )
        else:
            print_warning(f"{collection_name}: {summary}")


def format_search_results(
    query: str,
    results: Dict[str, Any],
    limit: int = 5,
    show_content: bool = True,
    verbose: bool = False,
) -> None:
    """Display search results with single top result and compact list of others.

    Shows the single most relevant chunk with full content excerpt in a card,
    then lists the next 4 matches in a compact format showing collection/label/chunk.

    Args:
        query: The search query
        results: Dictionary with collection names as keys and result data as values
        limit: Maximum number of total results to show (unused, kept for compatibility)
        show_content: Whether to show content previews
        verbose: Also print the raw document id (an opaque store identity, not
            a name) — the human label is the default identity row (#109)
    """
    console.print()

    if not show_content:
        # If content hidden, use compact format
        _show_all_results_compact(results, limit)
        return

    # Collect all chunks across all collections with their metadata
    all_chunks: List[ChunkInfo] = []
    total_docs = 0
    failed_collections: List[tuple[str, Any]] = []
    # Per-collection score direction (v2's "scoreKind"; v1 has none, so it
    # defaults to the ascending/lower-is-better convention — R6 byte-stable).
    higher_is_better_by_collection: Dict[str, bool] = {}
    # Raw scoreKind string per collection ("cosine"/"rerank"), threaded through
    # so rendered scores can carry a scale label (R6) — v1 collections have no
    # scoreKind key and stay absent from this dict (unlabeled, byte-stable).
    score_kind_by_collection: Dict[str, str] = {}

    for collection_name, collection_results in results.items():
        if "error" in collection_results:
            failed_collections.append((collection_name, collection_results["error"]))
            continue

        # Restrict to the known kinds: an unrecognized string (a malformed or
        # future-versioned manifest) must never be treated as higher-is-better
        # nor rendered as a trustworthy scale label — it's dropped to the same
        # "absent" state as a v1 collection instead.
        raw_score_kind = collection_results.get("scoreKind")
        is_known_score_kind = raw_score_kind in HIGHER_IS_BETTER
        higher_is_better_by_collection[collection_name] = is_known_score_kind
        if is_known_score_kind:
            score_kind_by_collection[collection_name] = raw_score_kind

        documents = collection_results.get("results", [])
        total_docs += len(documents)

        for doc in documents:
            doc_id = doc.get("id", "Unknown")
            # Identity inputs (#109): the document's own url (which may be
            # relative) plus the collection reader's base URL, so the renderer
            # can resolve it exactly as the machine payload does.
            doc_url = doc.get("url")
            doc_text = doc.get("text")
            source_url = collection_results.get("sourceUrl")
            path = _source_path(doc.get("path"), doc_url)
            matched_chunks = doc.get("matchedChunks", []) or doc.get(
                "matched_chunks", []
            )
            git = doc.get("git")
            if not isinstance(git, dict):
                git = {}
            # One label per document: every chunk of it is named by the heading
            # of the document's best-scoring chunk (#109). Previews stay
            # chunk-specific.
            doc_heading = _best_chunk_heading(matched_chunks)

            for i, chunk in enumerate(matched_chunks):
                all_chunks.append(
                    ChunkInfo(
                        collection=collection_name,
                        doc_id=doc_id,
                        path=path,
                        chunk=chunk,
                        chunk_index=i + 1,  # 1-indexed for display
                        url=doc_url if isinstance(doc_url, str) else "",
                        text=doc_text if isinstance(doc_text, str) else "",
                        source_url=source_url if isinstance(source_url, str) else "",
                        heading=doc_heading or "",
                        git=git,
                    )
                )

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

    if not all_chunks:
        if not failed_collections:
            print_warning(
                f'No results found for "{query}". '
                f"Try broadening your search terms or checking collection contents."
            )
        console.print()
        return

    # Sort chunks best-first. When a v2 collection is present (mixed or
    # v2-only) rank ALL chunks on one comparable measure — cosine relevance,
    # v1's squared-L2 mapped ``sim = 1 - d²/2`` (R11) — descending. When the
    # view is v1-only (no scoreKind anywhere) keep the EXACT pre-feature sort
    # (ascending raw distance), so v1-only display order is byte-identical (R6).
    # The displayed score is always the untouched raw score (preserved).
    any_v2 = any(higher_is_better_by_collection.values())
    if any_v2:

        def _sort_key(x: ChunkInfo) -> float:
            score_kind = score_kind_by_collection.get(x["collection"], "")
            return -unified_relevance(x["chunk"].get("score", 999), score_kind)
    else:

        def _sort_key(x: ChunkInfo) -> float:
            return x["chunk"].get("score", 999)

    all_chunks.sort(key=_sort_key, reverse=False)

    # Show top result with split meta/excerpt cards
    console.print(
        f"[{get_heading_style()}]Best Matched Search Result:[/{get_heading_style()}]"
    )
    console.print()
    # M1: chunk_number 0 is always just the document's filename — for NL
    # queries it often out-scores real content, so surfacing it as the
    # highlighted excerpt is a useless first impression. Pick the
    # highest-ranked chunk with real content instead; fall back to
    # all_chunks[0] if every candidate is content-free. Other Matches (below)
    # draws from this SAME filtered pool (R5) — otherwise a content-free
    # chunk skipped here survives unfiltered into Other Matches, ranked above
    # wherever the promoted top actually landed.
    non_free = [c for c in all_chunks if not _is_content_free(c)]
    top = non_free[0] if non_free else all_chunks[0]
    _show_top_result_split_cards(
        top,
        show_relevance=any_v2,
        score_kind_by_collection=score_kind_by_collection,
        verbose=verbose,
    )

    # Show next 4 results in compact format, excluding whichever chunk got
    # promoted to the highlighted top — by identity, so only the exact
    # promoted object is skipped, not other chunks with an equal score
    # (review finding: a content-free #1 promotes some all_chunks[k], k>=1,
    # which the old positional all_chunks[1:5] slice could still include,
    # duplicating it in both the highlight and the list). Drawn from
    # `non_free` (R5) so a content-free chunk never leaks into this list
    # either; falls back to `all_chunks` only when every chunk is
    # content-free (matching the fallback used for `top` above).
    others = [c for c in (non_free or all_chunks) if c is not top][:4]
    if others:
        console.print()
        console.print(
            f"[{get_heading_style()}]Other Search Query Matches[/{get_heading_style()}]"
        )
        console.print()

        for chunk_info in others:
            _show_compact_match(
                chunk_info,
                show_relevance=any_v2,
                score_kind_by_collection=score_kind_by_collection,
            )

    # Summary
    console.print()
    summary = create_summary(
        "Search Result",
        f"Found {len(all_chunks)} matching chunks across {total_docs} documents",
    )
    console.print(summary)
    console.print()


def _show_top_result_split_cards(
    chunk_info: ChunkInfo,
    show_relevance: bool = False,
    score_kind_by_collection: Dict[str, str] | None = None,
    verbose: bool = False,
) -> None:
    """Show the top result chunk in two cards: Meta and Excerpt."""

    collection = chunk_info["collection"]
    doc_id = chunk_info["doc_id"]
    chunk = chunk_info["chunk"]
    chunk_index = chunk_info["chunk_index"]
    identity = _identity(chunk_info)

    # --- METADATA CARD ---
    # Values enter `create_detail_card` as plain strings and are rendered through
    # a `rich.text.Text` sink, which is literal by construction — escaping here
    # would print the backslashes (docs/spec/lessons.md, 2026-09-03). Safety comes
    # from the projection, which strips ANSI/control characters (#109).
    meta_rows = []
    meta_rows.append(("Collection", collection))
    # Identity is a NAME first (#109): the raw document id names nothing and is
    # an opaque store key, so it only rides along when verbose.
    if identity.label:
        meta_rows.append(("Title", identity.label))
    location = _location_row(identity)
    if location is not None:
        meta_rows.append(location)

    score = chunk.get("score")
    score_str = (
        f"{score:.4f}"
        if isinstance(score, float)
        else (str(score) if score is not None else "N/A")
    )
    # R6: label the score with its scale (cosine/rerank) when known, so a
    # rerank score's unbounded range isn't mistaken for cosine's [0, 1].
    score_kind = (score_kind_by_collection or {}).get(collection)
    if score_kind:
        score_str = f"{score_str} ({score_kind})"
    meta_rows.append(("Score", score_str))

    # Mixed v1+v2 view: surface one comparable relevance measure right after
    # the raw score (M2/R11 CLI display) — v1-only view stays byte-identical
    # (R6), since ``show_relevance`` is only True when a v2 collection is
    # present in the result set.
    if show_relevance and isinstance(score, (int, float)):
        rel = unified_relevance(float(score), score_kind or "")
        meta_rows.append(("Relevance", f"{rel:.4f}"))

    meta_rows.append(("Chunk", str(chunk_index)))

    # Only in verbose: the raw ids are store identities, not names — the default
    # card's identity rows are Title/URL/Path (#109).
    chunk_id = chunk.get("id")
    if verbose:
        meta_rows.append(("Document", identity.document_id or doc_id))
        if chunk_id:
            meta_rows.append(("Match ID", chunk_id))

    # Additive: absent unless git provenance was requested and git answered.
    git = chunk_info.get("git")
    if git:
        meta_rows.append(("Last commit", _git_label(git)))
    # Additive: per-chunk blame, present only for chunks that recorded a line
    # span and only when --git-line-blame was requested.
    line_git = chunk.get("git")
    if isinstance(line_git, dict):
        span = ""
        if line_git.get("startLine") and line_git.get("endLine"):
            span = f"lines {line_git['startLine']}-{line_git['endLine']}"
        if line_git.get("uncommitted"):
            meta_rows.append(("Lines commit", f"uncommitted ({span})"))
        else:
            meta_rows.append(("Lines commit", f"{_git_label(line_git)} ({span})"))

    meta_card = create_detail_card(title="Top Result Meta", rows=meta_rows)
    console.print(meta_card)

    # --- EXCERPT CARD ---
    # Get chunk excerpt
    chunk_content_obj = chunk.get("content", {})
    if isinstance(chunk_content_obj, dict):
        chunk_content = chunk_content_obj.get("indexedData", "")
    else:
        chunk_content = chunk_content_obj
    # Indexed content is untrusted: strip terminal control characters before it
    # reaches the terminal (line breaks are legitimate here; the markup `escape`
    # below covers Rich syntax).
    excerpt = (
        strip_control(str(chunk_content), keep_newlines=True).strip()
        if chunk_content
        else ""
    )
    max_length = 1500
    display_excerpt = (
        excerpt if len(excerpt) <= max_length else excerpt[:max_length] + "..."
    )
    if _is_content_free(chunk_info):
        # The only surviving hit is the document's own name: presenting the path
        # as an "excerpt" reads like an empty result. Say what matched instead.
        display_excerpt = "Matched by document name — no passage of this document contained the query."

    # Use a subtle dim/muted style for the excerpt card with same width as meta card.
    # `display_excerpt` is indexed document content — untrusted — so it must be
    # escaped before entering this markup string; the surrounding dim-style
    # tags are ours and stay as-is (foundation/6c bug E2).
    excerpt_panel = Panel(
        f"[{get_dim_style()}]{escape(display_excerpt)}[/{get_dim_style()}]"
        if excerpt
        else f"[{get_dim_style()}][No excerpt available][/{get_dim_style()}]",
        title="Top Result Excerpt",
        border_style=get_card_border_style(),
        padding=get_card_padding(),
        style=get_secondary_style(),
        width=get_detail_card_width(),  # Match the meta card width
    )
    console.print(excerpt_panel)


def _show_compact_match(
    chunk_info: ChunkInfo,
    show_relevance: bool = False,
    score_kind_by_collection: Dict[str, str] | None = None,
) -> None:
    """Show a compact match: one identity line plus one excerpt-preview line."""
    collection = chunk_info["collection"]
    chunk = chunk_info["chunk"]
    chunk_index = chunk_info["chunk_index"]
    identity = _identity(chunk_info)
    score = chunk.get("score", "N/A")
    if isinstance(score, float):
        chunk_score = f"{score:.4f}"
    else:
        chunk_score = str(score)

    # R6: same scale label as the top-result meta card, kept before the
    # relevance suffix so both stay readable on one compact line.
    score_kind = (score_kind_by_collection or {}).get(collection)
    if score_kind:
        chunk_score = f"{chunk_score} ({score_kind})"

    # Mixed v1+v2 view: append the same comparable relevance measure shown on
    # the top card (M2/R11) — v1-only view stays byte-identical (R6).
    rel_suffix = ""
    if show_relevance and isinstance(score, (int, float)):
        rel = unified_relevance(float(score), score_kind or "")
        rel_suffix = f" / rel {rel:.4f}"

    # An opaque id names nothing (#109): the line carries the human label —
    # collection / label / chunk / score. Every value here is content-derived
    # and this is a markup-parsed `console.print`, so each one is escaped.
    label = identity.label or str(chunk_info["doc_id"])
    console.print(
        f"  • [{get_accent_style()}]{escape(collection)}[/{get_accent_style()}] / "
        f"{escape(label)} / "
        f"[{get_dim_style()}]Chunk {chunk_index}[/{get_dim_style()}] / "
        f"[{get_dim_style()}]{escape(chunk_score)}[/{get_dim_style()}]{rel_suffix}"
    )

    # A second, indented line with a one-line excerpt preview: the label says
    # which document, this says whether it is worth opening. A chunk that
    # carried no text says so instead of printing a blank line.
    excerpt = preview(_chunk_text(chunk_info))
    if excerpt is None:
        excerpt = "(no matched text)"
    # `soft_wrap` keeps it ONE line: a narrow terminal crops the tail instead of
    # folding a second line into the list.
    console.print(
        f"     [{get_dim_style()}]{escape(excerpt)}[/{get_dim_style()}]",
        soft_wrap=True,
    )


def _show_all_results_compact(results: Dict[str, Any], limit: int) -> None:
    """Show all results in compact format when content is hidden."""
    total_results = 0
    failed_collections: List[tuple[str, Any]] = []

    for collection_name, collection_results in results.items():
        if "error" in collection_results:
            failed_collections.append((collection_name, collection_results["error"]))
            continue

        documents = collection_results.get("results", [])
        if not documents:
            continue

        total_results += len(documents)

        # Collection header — collection_name/doc_id are content-derived, so
        # escape them before entering markup (foundation/6c bug E2).
        console.print(
            f"[{get_accent_style()}]{escape(collection_name)}[/{get_accent_style()}] [{get_dim_style()}]({len(documents)} results)[/{get_dim_style()}]"
        )

        # List results
        for i, doc in enumerate(documents[:limit], 1):
            doc_id = _doc_label(doc, collection_results.get("sourceUrl"))
            console.print(f"  {i}. {escape(doc_id)}")

        console.print()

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

    # Summary
    console.print()
    if total_results > 0:
        console.print(create_summary("Search Result", f"{total_results} results"))
    elif not failed_collections:
        console.print(f"[{get_dim_style()}]No results found[/{get_dim_style()}]")

    console.print()


def format_search_results_compact(
    query: str,
    results: Dict[str, Any],
    limit: int = 10,
) -> None:
    """Display search results in compact list format.

    Args:
        query: The search query
        results: Dictionary with collection names as keys and result data as values
        limit: Maximum number of results to show per collection
    """

    total_results = 0
    failed_collections: List[tuple[str, Any]] = []

    for collection_name, collection_results in results.items():
        if "error" in collection_results:
            failed_collections.append((collection_name, collection_results["error"]))
            continue

        documents = collection_results.get("results", [])
        if not documents:
            continue

        total_results += len(documents)

        # R6: same scale label the meta card and `_show_compact_match` render.
        # This loop is already scoped to one collection, so the per-collection
        # lookup those functions do through `score_kind_by_collection` reduces
        # to reading the collection's own raw `scoreKind` here. v1 collections
        # carry no `scoreKind` key and stay unlabeled (byte-stable); an
        # unrecognized kind (malformed/future manifest) is treated the same
        # way — never rendered as a trustworthy label.
        raw_score_kind = collection_results.get("scoreKind")
        score_kind = raw_score_kind if raw_score_kind in HIGHER_IS_BETTER else None

        # Collection header — collection_name/doc_id are content-derived, so
        # escape them before entering markup (foundation/6c bug E2).
        console.print(
            f"[{get_accent_style()}]{escape(collection_name)}[/{get_accent_style()}] [{get_dim_style()}]({len(documents)} results)[/{get_dim_style()}]"
        )

        # List results
        for i, doc in enumerate(documents[:limit], 1):
            doc_id = _doc_label(doc, collection_results.get("sourceUrl"))
            score = doc.get("score")

            if score is not None:
                score_text = f"{score:.4f}" if isinstance(score, float) else str(score)
                if score_kind:
                    score_text = f"{score_text} ({score_kind})"
                score_str = f" [{score_text}]"
                console.print(
                    f"  {i}. {escape(doc_id)}[{get_dim_style()}]{score_str}[/{get_dim_style()}]"
                )
            else:
                console.print(f"  {i}. {escape(doc_id)}")

        console.print()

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

    # Summary
    console.print()
    if total_results > 0:
        console.print(create_summary("Search Result", f"{total_results} results"))
    elif not failed_collections:
        console.print(f"[{get_dim_style()}]No results found[/{get_dim_style()}]")

    console.print()
