"""Where a hit sits — one normaliser for every surface.

The ``indexed.search/1`` contract (``indexed.protocols.results``) lets a locator
state only what the index actually knows about a hit's position: a 1-based
inclusive line span for code, a page for paginated documents, a heading path for
prose, or nothing at all. The CLI/MCP payload builder and the LSP server both
answer from it, so the conversion lives here instead of being mirrored in two
presentation modules that can silently drift apart.

Leaf-layer on purpose: imports ``indexed.protocols`` only, so every consumer —
including the top-layer presentation surfaces — may use it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from indexed.protocols.results import Locator


def refreshed_at(updated_time: object) -> Optional[str]:
    """A manifest's ``updatedTime``, unchanged, or ``None`` when it states no time."""
    if not isinstance(updated_time, str) or not updated_time:
        return None
    try:
        datetime.fromisoformat(updated_time)
    except ValueError:
        return None
    return updated_time


def build_locator(metadata: Optional[Dict[str, Any]], doc_url: str) -> Locator:
    """Say where a hit sits — and say nothing it does not know.

    Precision order: a line span outranks a page, which outranks a heading
    path, which outranks the bare document. Sources differ: tree-sitter code
    chunks carry ``start_line``/``end_line`` (0-based, inclusive) and a
    ``file_path``; Docling-parsed PDFs/DOCX carry ``page``; Markdown, Jira,
    Confluence and Outline carry ``headings`` only. A source with none of
    them gets ``kind: "document"`` rather than an invented range.
    """
    meta = metadata or {}

    path = meta.get("file_path") or _path_from_url(doc_url)
    start, end = meta.get("start_line"), meta.get("end_line")
    if isinstance(start, int) and isinstance(end, int) and path:
        # 0-based inclusive on disk -> 1-based inclusive here: what `grep -n`
        # prints and what every editor shows.
        return {
            "kind": "line_span",
            "path": path,
            "start_line": start + 1,
            "end_line": end + 1,
        }

    page = meta.get("page")
    if isinstance(page, int) and page > 0:
        locator: Locator = {"kind": "page", "page": page}
        if path:
            locator["path"] = path
        return locator

    headings = meta.get("headings")
    if isinstance(headings, list):
        # Decide the kind AFTER cleaning: the Markdown/Jira converters emit
        # ``headings: [""]`` for whole-file chunks, and a ``headings`` locator
        # declaring an empty path would claim a precision the chunk does not
        # have. An empty cleaning means "position unknown" -> ``document``.
        cleaned = [h.strip() for h in headings if isinstance(h, str) and h.strip()]
        if cleaned:
            locator: Locator = {"kind": "headings", "headings": cleaned}
            if path:
                locator["path"] = path
            return locator

    bare: Locator = {"kind": "document"}
    if path:
        bare["path"] = path
    return bare


def chunk_parts(chunk_data: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """Pull ``(text, metadata)`` out of a matched chunk's ``content``.

    v1 puts the raw converted chunk there (``{indexedData, metadata}``); v2
    used to put ``{indexedData}`` only, so v2 hits lost their locator — both
    engines now carry ``metadata`` when the chunk has any. A plain string
    ``content`` is text with no metadata; dropping it would hide a real hit.
    """
    content = chunk_data.get("content")
    if isinstance(content, str):
        return content, {}
    if not isinstance(content, dict):
        return "", {}
    metadata = content.get("metadata")
    text = content.get("indexedData") or ""
    if not isinstance(text, str):
        text = str(text)
    return text, metadata if isinstance(metadata, dict) else {}


def strip_context_prefix(text: str, metadata: Dict[str, Any]) -> str:
    """Remove the exact code context prefix while preserving other text."""
    path = metadata.get("file_path")
    if isinstance(path, str) and path:
        prefix = f"# {path}\n"
        if text.startswith(prefix):
            return text[len(prefix) :]
    return text


def embedding_text(text: str, metadata: Dict[str, Any]) -> str:
    """Return the chunk text an embedder should see: content, not location.

    The v1 parsers prefix a chunk with its source path — plaintext as
    ``<path>\\n``, the code chunker as ``# <path>\\n`` — and the converters keep
    that prefixed string as the chunk's ``indexedData``. Embedding it makes a
    short document's vector describe *where the file lives*: the same content
    scored 0.9135 under a 26-char path and 0.5846 under an 80-char one, so
    relevance moved with directory depth and the abstention floor dropped
    literal matches (#397 follow-up).

    Only the leading path line is removed; the stored payload is untouched, so
    ``locator``/``text``/``path`` still say where the hit sits. Chunks with no
    path (a file's relative-path chunk, heading-only Docling chunks) are
    returned unchanged.
    """
    path = metadata.get("file_path")
    if isinstance(path, str) and path:
        for prefix in (f"# {path}\n", f"{path}\n"):
            if text.startswith(prefix):
                return text[len(prefix) :]
    return text


def _path_from_url(url: str) -> str:
    """``file:///a/b.py`` -> ``/a/b.py``; anything else is left alone."""
    if url.startswith("file://"):
        return url[len("file://") :]
    return ""


__all__ = [
    "build_locator",
    "chunk_parts",
    "embedding_text",
    "refreshed_at",
    "strip_context_prefix",
]
