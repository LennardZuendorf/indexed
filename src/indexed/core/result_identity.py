"""Who a search hit belongs to, in the one shape every surface renders (#109).

A hit used to be identified by a raw document id — a UUID, a page hash, an
opaque `source_id` — in the CLI card, in the compact match list and, implicitly,
in the machine payload. That is an identity for the store, not for a person or
an agent reading the result: it names nothing, and it cannot be opened.

This module derives the one *human* identity from the data every search already
carries: the document's text/heading, its url and path, and the collection's
stored ``reader`` block. It is framework-neutral (no Rich/typer/fastmcp import)
so the CLI and the MCP payload builder resolve the same label and the same URL
from the same inputs instead of drifting into two lookalike rules.

Rules the projection encodes:

- **A label states its own provenance.** ``label_source`` is one of ``title``,
  ``heading``, ``text``, ``path``, ``id`` — auditable, because "why does this
  hit say 'Invalidation'?" must have an answer.
- **A relative URL is resolved only against a real http(s) base.** When the
  collection's reader gives no such base, the URL is returned unchanged with
  ``resolved=False``: a caller may show it as relative, but nothing invents an
  absolute link. Absolute URLs and local paths pass through intact.
- **Untrusted text never reaches a terminal raw.** Labels and previews come
  from indexed documents, so ANSI sequences and control characters are stripped
  here (display-safety, not markup: escaping stays the renderer's job).
- **Nothing raises.** A missing or garbage field degrades to ``None`` or to the
  document id; a display projection must never be able to fail a search.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Optional
from urllib.parse import unquote, urljoin, urlparse

from indexed.core.source_metadata import source_metadata

#: ``label_source`` vocabulary: where the label actually came from.
LabelSource = Literal["title", "heading", "text", "path", "id"]

#: Longest label kept in full; longer labels are cut with ``...``.
LABEL_MAX = 80

#: Longest one-line excerpt preview kept in full.
PREVIEW_MAX = 120

#: ASCII marker, matching the excerpt card's existing ``...`` convention.
_ELLIPSIS = "..."

#: CSI/OSC escape sequences (colours, cursor moves) — removed whole, so stripping
#: them does not leave their ``[31m`` payload behind as visible text.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")

#: Remaining control characters plus bidi/zero-width overrides.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\ufeff]")

#: The same, minus the line breaks a multi-line block legitimately contains.
_CONTROL_KEEP_LINES = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\ufeff]"
)

#: Markdown prefixes a document's first line may wear as a heading.
_MD_PREFIX = re.compile(r"^(?:#{1,6}\s+|>\s*|\*\*|__|[-+*]\s+)")

#: A Windows drive path (`C:\x` / `C:/x`) is a local path, not a `c:` URL.
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def strip_control(text: str, keep_newlines: bool = False) -> str:
    """Remove ANSI escapes and control characters from untrusted display text.

    ``keep_newlines`` preserves ``\\n`` and ``\\t`` for a multi-line sink (the
    excerpt panel); single-line fields (labels, urls, paths) must not carry them.
    """
    stripped = _ANSI.sub("", text)
    if keep_newlines:
        return _CONTROL_KEEP_LINES.sub("", stripped)
    return _CONTROL.sub("", stripped)


def _text(value: Any) -> Optional[str]:
    """A display string, or ``None`` — numbers/containers are not identities."""
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _collapse(value: Any) -> Optional[str]:
    """One line of untrusted text: ANSI/control removed, whitespace collapsed."""
    raw = _text(value)
    if raw is None:
        return None
    collapsed = " ".join(_ANSI.sub("", raw).split())
    return _CONTROL.sub("", collapsed).strip() or None


def truncate(text: str, limit: int = LABEL_MAX) -> str:
    """Cut ``text`` to ``limit`` characters, marking the cut with ``...``."""
    if limit <= len(_ELLIPSIS):
        return _ELLIPSIS[:limit]
    if len(text) <= limit:
        return text
    return text[: limit - len(_ELLIPSIS)].rstrip() + _ELLIPSIS


def preview(text: Any, limit: int = PREVIEW_MAX) -> Optional[str]:
    """One whitespace-collapsed line of ``text``, or ``None`` when it is empty.

    ``None`` (not ``""``) is the honest answer for a chunk with no content: the
    caller can then say so instead of printing a blank line.
    """
    raw = _text(text)
    if raw is None:
        return None
    collapsed = _collapse(raw)
    if collapsed is None:
        return None
    return truncate(collapsed, limit)


def _one_line(value: Any) -> Optional[str]:
    """A single trimmed line, control characters removed, or ``None``."""
    return _collapse(value)


def _without_markdown(line: str) -> Optional[str]:
    """Strip heading/emphasis markers from a first line; ``None`` if only markers."""
    text = line
    while True:
        stripped = _MD_PREFIX.sub("", text, count=1).strip()
        if stripped == text:
            break
        text = stripped
        if not text:
            return None
    text = re.sub(r"\s*#+\s*$", "", text)
    for marker in ("**", "__"):
        if text.endswith(marker) and len(text) > len(marker):
            text = text[: -len(marker)].rstrip()
            break
    return text or None


def _first_text_line(value: Any) -> Optional[str]:
    """The first non-empty line of a document's text, markdown markers removed."""
    raw = _text(value)
    if raw is None:
        return None
    for line in raw.splitlines():
        cleaned = _collapse(line)
        if cleaned is None:
            continue
        title = _without_markdown(cleaned)
        if title:
            return title
    return None


def _urlparse(value: str) -> Optional[Any]:
    """``urlparse`` that turns malformed input into ``None`` instead of raising.

    Python raises ``ValueError`` for an unmatched IPv6 bracket
    (``https://[broken``), and a display projection must never be able to fail
    a search — the "nothing raises" promise in the module docstring includes
    hostile or corrupted URLs.
    """
    try:
        return urlparse(value)
    except ValueError:
        return None


def _basename(value: Any) -> Optional[str]:
    """The last path segment of a path or url, or ``None``.

    For an http(s)/``file`` url the segment comes from the parsed *path*: a
    query or fragment is not part of the name. Decoding happens before the
    final control strip, so a ``%1b`` that decodes to ESC is removed rather
    than smuggled to a terminal.
    """
    raw = _text(value)
    if raw is None:
        return None
    cleaned = strip_control(raw)
    parsed = _urlparse(cleaned)
    if parsed is not None and parsed.scheme in ("file", "http", "https"):
        decoded = strip_control(unquote(parsed.path)) or cleaned
        cleaned = decoded
    cleaned = cleaned.rstrip("/\\")
    if not cleaned:
        return None
    return strip_control(cleaned.replace("\\", "/").rsplit("/", 1)[-1]) or None


def _valid_http_base(value: Any) -> Optional[str]:
    """``value`` when it is a usable http(s) base URL, otherwise ``None``."""
    raw = _text(value)
    if raw is None:
        return None
    cleaned = strip_control(raw)
    parsed = _urlparse(cleaned)
    if parsed is not None and parsed.scheme in ("http", "https") and parsed.netloc:
        return cleaned
    return None


def _reader_base(reader: Any) -> Optional[str]:
    """The base URL the collection's stored ``reader`` block records, if any.

    Reuses ``source_metadata`` so "which reader key is the URL" is decided in one
    place (``baseUrl`` → ``graphqlUrl`` → ``host``), never re-derived here.
    """
    if not isinstance(reader, Mapping):
        return None
    return _valid_http_base(source_metadata(reader)["source_url"])


def _is_local_location(cleaned: str) -> bool:
    """Whether a cleaned value names a local file rather than a web address."""
    if cleaned.startswith("file://"):
        return True
    if _WINDOWS_DRIVE.match(cleaned):
        return True
    return cleaned.startswith(("/", "\\\\"))


def is_local_location(value: Any) -> bool:
    """True for a local path / ``file://`` url, False for a web or relative url."""
    raw = _text(value)
    if raw is None:
        return False
    return _is_local_location(strip_control(raw))


def display_path(path: Any, url: Any = None) -> Optional[str]:
    """The local source file for a hit: a ``file://`` url beats its store path.

    v1 stores each document's ``path`` as the on-disk document JSON
    (``<collection>/documents/<id>.json``) while ``url`` is the real
    ``file://`` source; a v2 ``path`` is already the source path. Prefer the
    file url whenever the source stated one, so a display label or location
    never names the store.
    """
    raw_url = _text(url)
    if raw_url:
        cleaned = strip_control(raw_url)
        if cleaned.startswith("file://"):
            parsed = _urlparse(cleaned)
            if parsed is not None and parsed.path:
                return strip_control(unquote(parsed.path)) or None
    raw_path = _text(path)
    return strip_control(raw_path) if raw_path else None


def _urljoin(base: str, ref: str) -> Optional[str]:
    """``urljoin`` bounded to a real http(s) result; ``None`` when it is not."""
    try:
        joined = urljoin(base, ref)
    except ValueError:
        return None
    parsed = _urlparse(joined)
    if parsed is not None and parsed.scheme in ("http", "https") and parsed.netloc:
        return joined
    return None


def _resolve_url(url: Any, base: Optional[str]) -> tuple[Optional[str], bool]:
    """``(url, resolved)`` — resolve a relative url against a real http(s) base.

    A root-relative reference (``/browse/ABC-1``) is resolved against the web
    base's origin; with no web base a leading ``/`` is a local absolute path and
    stays as-is. ``file://``, Windows-drive and UNC paths are local, never web.
    """
    raw = _text(url)
    if raw is None:
        return None, False
    cleaned = strip_control(raw)
    if not cleaned:
        return None, False
    if (
        cleaned.startswith("file://")
        or _WINDOWS_DRIVE.match(cleaned)
        or cleaned.startswith("\\\\")
    ):
        return cleaned, True
    parsed = _urlparse(cleaned)
    if parsed is not None and parsed.scheme:
        # Any absolute URL — http(s) or an opaque scheme.
        return cleaned, True
    if cleaned.startswith("/") and base is None:
        # No web base to join onto: a leading "/" is a local absolute path.
        return cleaned, True
    if base is not None:
        joined = _urljoin(base, cleaned)
        if joined is not None:
            return joined, True
    return cleaned, False


@dataclass(frozen=True)
class ResultIdentity:
    """The display identity of one matched document.

    ``label``/``label_source`` answer *what am I looking at*, ``url``/``path``
    answer *where do I open it*, ``resolved`` says whether ``url`` is absolute.
    """

    label: Optional[str]
    label_source: Optional[LabelSource]
    url: Optional[str]
    resolved: bool
    path: Optional[str]
    document_id: Optional[str]


def result_identity(
    *,
    document_id: Any = None,
    title: Any = None,
    heading: Any = None,
    text: Any = None,
    url: Any = None,
    path: Any = None,
    reader: Any = None,
    base_url: Any = None,
) -> ResultIdentity:
    """Project the raw per-result data onto its display identity.

    Precedence for the label: explicit ``title`` → matched ``heading`` → first
    non-empty line of the document ``text`` (markdown markers stripped) →
    ``path``/``url`` basename → the document id (``label_source="id"``).

    ``reader`` is the collection's stored reader block; ``base_url`` is an
    already-projected base (what ``indexed.search/1`` carries as ``sourceUrl``).
    A relative ``url`` is resolved only when one of them is a valid http(s) base.

    Never raises: every argument may be missing, ``None`` or garbage.
    """
    clean_id = _one_line(document_id)
    raw_path = _text(path)
    # A path keeps its internal whitespace (a real directory may contain it);
    # only control characters are unsafe to show.
    clean_path = strip_control(raw_path) if raw_path else None

    base = _valid_http_base(base_url) or _reader_base(reader)
    resolved_url, resolved = _resolve_url(url, base)

    label: Optional[str] = None
    label_source: Optional[LabelSource] = None
    candidates: list[tuple[LabelSource, Optional[str]]] = [
        ("title", _one_line(title)),
        ("heading", _one_line(heading)),
        ("text", _first_text_line(text)),
        ("path", _basename(clean_path) if clean_path else None),
        ("path", _basename(resolved_url) if resolved_url else None),
    ]
    for source, candidate in candidates:
        if candidate:
            label, label_source = truncate(candidate), source
            break
    if label is None and clean_id:
        label, label_source = truncate(clean_id), "id"

    return ResultIdentity(
        label=label,
        label_source=label_source,
        url=resolved_url,
        resolved=resolved,
        path=clean_path,
        document_id=clean_id,
    )


def is_identity_text(
    text: Any,
    *,
    document_id: Any = None,
    path: Any = None,
    url: Any = None,
) -> bool:
    """True when ``text`` only restates the document's own identity.

    A collection's synthetic document node (``chunk 0``) carries the document's
    name — in v1 the source path, in v2 the file name — not a passage. Its
    vector therefore describes *where* the file is: a query that names the file
    matches it almost purely, and mean-pooled similarity has no length term, so
    it outranks the paragraphs that actually answer
    (``docs/spec/lessons.md``). Such a node is document metadata, not evidence,
    and must not be presented as a hit.

    Never raises: every argument may be missing, ``None`` or garbage.
    """
    value = _one_line(strip_control(str(text))) if text is not None else None
    if not value:
        return False
    # The v1 code chunker prefixes a chunk with ``# <path>``; a header chunk
    # that is nothing but that line is the same identity node in disguise.
    if value.startswith("# "):
        value = value[2:].strip()
    if not value:
        return False
    names: set[str] = set()
    # The document's own id and path are the identity; the url is the same
    # document in another notation. Only the id/path basenames are compared —
    # a url basename can be a short opaque key, and a real passage is allowed
    # to be exactly that string.
    for candidate, with_basename in ((document_id, True), (path, True), (url, False)):
        if candidate is None:
            continue
        cleaned = _one_line(strip_control(str(candidate)))
        if not cleaned:
            continue
        names.add(cleaned)
        if with_basename:
            base = _basename(cleaned)
            if base:
                names.add(base)
    return value in names


__all__ = [
    "LABEL_MAX",
    "PREVIEW_MAX",
    "LabelSource",
    "ResultIdentity",
    "display_path",
    "is_identity_text",
    "is_local_location",
    "preview",
    "result_identity",
    "strip_control",
    "truncate",
]
