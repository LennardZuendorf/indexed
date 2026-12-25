"""Turn a Notion page into indexed chunks and record the links it holds."""

from __future__ import annotations

import base64
import html
import re
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional
from urllib.parse import unquote, urlsplit

from loguru import logger

from .schema import normalize_id

_MEDIA = {"file", "image", "pdf", "video", "audio"}
_ATTRS = r"""(?:[^<>"'/]|/(?!>)|"[^"]*"|'[^']*')*"""
_TAG = re.compile(
    r"<(?P<tag>page|database|mention(?:-[a-z-]+)?|bookmark|embed|link-preview|unknown"
    r"|file|image|pdf|video|audio)(?![\w-])"
    rf"(?P<attrs>{_ATTRS})"
    r"(?:/>|>(?:(?P<inner>(?:(?!<(?P=tag)(?![\w-])).)*?)</(?P=tag)\s*>)?)",
    re.S,
)
_ATTR = re.compile(r"""(?<![-\w])([\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
# A Markdown link up to its destination; the label may hold one level of brackets.
_LINK_HEAD = re.compile(r"(!?)\[((?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]\(")
_ESCAPE = re.compile(r"\\([()\[\]_&*~])")
_FENCE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\1[ \t]*$")
_BARE = re.compile(r"""https?://[^\s<>"`|]+""")
# Where a destination has to end: scanning on would be quadratic.
_LINK_STOP = re.compile(r"\]\(|\n")
_PARAM = re.compile(r"(?:[?&;]|%3F|%26)([\w-]+)(?:=|%3D)", re.I)
# One unbroken URL, or a tag attribute, the only place text holds one with spaces.
_TOKEN = re.compile(r"""https?://[^\s<>"'`|]+(?:'[^\s<>"'`|]+)*""", re.I)
_ATTR_URL = re.compile(r"""(=\s*(["']))(https?://[^\n<>]*?)(?=\2)""", re.I)
_GITHUB = re.compile(r"/([\w.-]+)/([\w.-]+)/(issues|pull)/(\d+)(?:/|$)")


def page_url(id: str) -> str:
    """Return the id form of a page URL, which a rename does not change."""
    return f"https://www.notion.so/{normalize_id(id).replace('-', '')}"


def _page_id(url: str) -> Optional[str]:
    try:
        return normalize_id(url)
    except ValueError:
        return None


def _signed(url: str) -> bool:
    """Tell an absolute URL that carries a signature from an ordinary one."""
    if not url.lower().startswith(("http://", "https://")):
        return False
    names = {name.lower() for name in _PARAM.findall(url)}
    return (
        any(name.startswith(("x-amz-", "x-goog-")) for name in names)
        or bool(names & {"signature", "awsaccesskeyid"})
        or ("sig" in names and bool(names & {"se", "sv"}))
        or {"policy", "key-pair-id"} <= names
    )


def _scrub_token(match: re.Match) -> str:
    url = match[0].rstrip(".,;:!?)]}*_~")
    return match[0][len(url) :] if _signed(url) else match[0]


def _scrub(value: Any) -> Any:
    """Remove signed URLs from every string in ``value``."""
    if isinstance(value, str):
        value = _sub_links(
            value, lambda _, label, url: _scrub(label) if _signed(url) else None
        )
        value = _ATTR_URL.sub(lambda m: m[1] if _signed(m[3]) else m[0], value)
        return _TOKEN.sub(_scrub_token, value)
    if isinstance(value, dict):
        return {_scrub(key): _scrub(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


def _trim(url: str) -> str:
    """Cut a bare URL at the first unmatched closer and drop punctuation."""
    depth = {")": 0, "]": 0}
    for index, char in enumerate(url):
        if char in "([":
            depth[")" if char == "(" else "]"] += 1
        elif char in depth:
            if not depth[char]:
                url = url[:index]
                break
            depth[char] -= 1
    return _ESCAPE.sub(r"\1", url).rstrip(".,;:!?*_~}\\'")


def _destination(text: str, start: int) -> Optional[tuple[str, int]]:
    """Return the destination that opens at ``start`` and where the link ends."""
    stop = _LINK_STOP.search(text, start)
    limit = stop.start() if stop else len(text)
    end, depth = None, 0
    angle = text.startswith("<", start)
    index = max(text.find(">", start, limit) + 1, start) if angle else start
    while index < limit:
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            if not depth:
                end = index
                break
            depth -= 1
        index += 2 if text[index] == "\\" else 1
    if end is None:
        # Unbalanced "(": the last ")" before whitespace closes the link.
        word = re.compile(r"\S*\)").match(text, start, limit)
        if not word:
            return None
        end = word.end() - 1
    target = re.sub(r"""\s+(?:"[^"]*"|'[^']*')$""", "", text[start:end].strip())
    if angle:
        target = target[1:].rsplit(">", 1)[0]
    return _ESCAPE.sub(r"\1", target), end + 1


def _md_links(text: str) -> Iterator[tuple[int, int, str, str, str]]:
    """Yield ``(start, end, bang, label, destination)`` per Markdown link."""
    position = 0
    while head := _LINK_HEAD.search(text, position):
        found = _destination(text, head.end())
        position = found[1] if found else head.end()
        if found:
            yield head.start(), position, head[1], head[2], found[0]


def _sub_links(text: str, replace: Callable[[str, str, str], Optional[str]]) -> str:
    """Replace each Markdown link for which ``replace`` returns a string."""
    parts, position = [], 0
    for start, end, bang, label, url in _md_links(text):
        new = replace(bang, label, url)
        if new is not None:
            parts += [text[position:start], new]
            position = end
    return "".join([*parts, text[position:]])


def _urls(text: str) -> list[str]:
    """Return the URLs in ``text`` in order; link destinations are taken whole."""
    found, rest = [], list(text)
    for start, end, _, label, url in _md_links(text):
        if url.startswith(("http://", "https://")):
            found.append((start, url))
        if label != url:
            found += [(start, _trim(m[0])) for m in _BARE.finditer(label)]
        rest[start:end] = " " * (end - start)
    found += [(m.start(), _trim(m[0])) for m in _BARE.finditer("".join(rest))]
    return [url for _, url in sorted(found, key=lambda pair: pair[0])]


def _link(label: str, url: str) -> str:
    label = " ".join(_scrub(label).split())
    if label != url:
        label = label.replace("[", "").replace("]", "")
    if not url.startswith(("http://", "https://")) or _signed(url):
        return label
    url = url.replace("<", "%3C").replace(">", "%3E")
    # Angle brackets keep a destination whole that parentheses would cut.
    whole = " " not in url and _destination(f"{url})", 0) == (url, len(url) + 1)
    return f"[{label or url}]({url if whole else f'<{url}>'})"


def _media(label: str, url: str) -> str:
    # A signed URL changes on every fetch: keep the name, never the URL.
    if not _signed(url):
        return _link(label, url)
    return _scrub(label).strip() or unquote(url.split("?")[0].rsplit("/", 1)[-1])


def _attrs(match: re.Match) -> dict[str, str]:
    return {
        name: html.unescape(double or single)
        for name, double, single in _ATTR.findall(match["attrs"])
    }


def _mention_text(tag: str, attrs: Mapping[str, str]) -> str:
    """Return what a mention without label or URL shows."""
    if tag == "mention-date":
        return " → ".join(filter(None, [attrs.get("start"), attrs.get("end")]))
    return " ".join(filter(None, attrs.values()))


def _tag_url(attrs: Mapping[str, str]) -> str:
    return attrs.get("url") or attrs.get("source") or attrs.get("src") or ""


def media_urls(markdown: str) -> dict[str, str]:
    """Return ``{url: tag}`` of each file, image and PDF; video and audio stay links."""
    text = _FENCE.sub("", markdown)
    found = [
        (_tag_url(_attrs(m)), m["tag"])
        for m in _TAG.finditer(text)
        if m["tag"] in ("file", "image", "pdf")
    ]
    found += [(url, "image") for _, _, bang, _, url in _md_links(text) if bang]
    return {url: tag for url, tag in found if url}


def child_ids(markdown: str) -> list[str]:
    """Return the ids of the child pages and databases the page shows."""
    found = [
        _page_id(_tag_url(_attrs(match)))
        for match in _TAG.finditer(_FENCE.sub("", markdown))
        if match["tag"] in ("page", "database")
    ]
    return list(dict.fromkeys(filter(None, found)))


def replace_unknown(markdown: str, replace: Callable[[str], Optional[str]]) -> str:
    """Swap each ``<unknown>`` tag whose URL ``replace`` answers for."""

    def tag(match: re.Match) -> str:
        if match["tag"] != "unknown":
            return match[0]
        new = replace(_tag_url(_attrs(match)))
        return match[0] if new is None else new

    return _TAG.sub(tag, markdown)


def rewrite_tags(markdown: str, titles: Mapping[str, str]) -> str:
    """Rewrite Notion's tags as Markdown links, which survive chunking."""

    def tag(match: re.Match) -> str:
        attrs = _attrs(match)
        url = _tag_url(attrs)
        inner = _sub_links(rewrite(match["inner"] or ""), lambda _, text, __: text)
        label = re.sub(r"<[^>]*>", "", inner).strip()
        label = label or titles.get(_page_id(url) or "", "") or attrs.get("alt", "")
        if not (label or url) and match["tag"].startswith("mention"):
            label = _mention_text(match["tag"], attrs)
        return (_media if match["tag"] in _MEDIA else _link)(label, url)

    def image(bang: str, label: str, url: str) -> Optional[str]:
        return _media(label, url) if bang else None

    def rewrite(text: str) -> str:
        return _TAG.sub(tag, _sub_links(text, image))

    # Fenced code is quoted text, not Notion markup.
    parts, start = [], 0
    for fence in _FENCE.finditer(markdown):
        parts += [rewrite(markdown[start : fence.start()]), fence[0]]
        start = fence.end()
    return _scrub("".join([*parts, rewrite(markdown[start:])]))


def _classify(url: str) -> dict[str, str]:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").removeprefix("www.")
    except ValueError:
        return {"kind": "url"}
    if host == "github.com" and (match := _GITHUB.match(parts.path)):
        owner, repo, what, number = match.groups()
        kind = "github_pr" if what == "pull" else "github_issue"
        return {"kind": kind, "ref": f"{owner}/{repo}#{number}"}
    if host in ("notion.so", "app.notion.com") or host.endswith(".notion.site"):
        if id := _page_id(url):
            view = re.search(r"(?:^|&)v=", parts.query)
            return {"kind": "notion_database" if view else "notion_page", "ref": id}
    return {"kind": "url"}


def extract_links(
    body: str, parent_url: Optional[str], properties: Mapping[str, list[str]]
) -> list[dict]:
    """Return ``{url, via, kind, ref?}`` for each link, once per origin."""
    found = [(parent_url, "parent")] if parent_url else []
    found += [
        (u, f"property:{name}") for name, urls in properties.items() for u in urls
    ]
    found += [(url, "body") for url in _urls(body)]
    return [
        {"url": url, "via": via, **_classify(url)}
        for url, via in dict.fromkeys(found)
        if not _signed(url)
    ]


def _plain(rich: list[dict]) -> str:
    return "".join(item.get("plain_text", "") for item in rich)


def _rich(rich: list[dict]) -> str:
    """Render rich text, keeping each link."""
    parts = []
    for item in rich:
        text, href = item.get("plain_text", ""), item.get("href")
        if href and href.startswith("/"):
            href = f"https://www.notion.so{href}"
        parts.append(_link(text, href) if href else text)
    return "".join(parts)


def _render(prop: dict) -> str:
    """Return a property value as text; empty for unknown types."""
    kind = prop.get("type", "")
    value = prop.get(kind)
    if value is None:
        return ""
    match kind:
        case "title" | "rich_text":
            return _rich(value)
        case "url":
            return "" if _signed(str(value).strip()) else str(value)
        case "number" | "string" | "email" | "phone_number":
            return str(value)
        case "created_time" | "last_edited_time":
            return str(value)
        case "checkbox" | "boolean":
            return "yes" if value else "no"
        case "select" | "status" | "created_by" | "last_edited_by":
            return value.get("name") or ""
        case "multi_select" | "people":
            return ", ".join(v["name"] for v in value if v.get("name"))
        case "date":
            return " → ".join(filter(None, [value.get("start"), value.get("end")]))
        case "files":
            return ", ".join(
                _media(f.get("name", ""), f["external"]["url"])
                if f.get("type") == "external"
                else f.get("name", "")
                for f in value
            )
        case "formula":
            return _render(value)
        case "rollup" | "array":
            if kind == "rollup":
                return _render(value)
            return ", ".join(filter(None, map(_render, value)))
        case "unique_id":
            number = value.get("number")
            return "-".join(str(v) for v in (value.get("prefix"), number) if v)
        case "verification":
            return value.get("state") or ""
    return ""


def _property_urls(prop: dict) -> list[str]:
    """Return a property's URLs, taking the structured ones whole."""
    kind = prop.get("type", "")
    value = prop.get(kind)
    if not value:
        return []
    match kind:
        case "url":
            url = str(value).strip()
            return [url] if url.startswith(("http://", "https://")) else _urls(url)
        case "rich_text":
            found = []
            for item in value:
                if href := item.get("href"):
                    if href.startswith("/"):
                        href = f"https://www.notion.so{href}"
                    found.append(href)
                else:
                    found += _urls(item.get("plain_text", ""))
            return found
        case "files":
            return [
                f["external"]["url"]
                for f in value
                if f.get("type") == "external" and not _signed(f["external"]["url"])
            ]
        case "formula" | "rollup":
            return _property_urls(value)
        case "array":
            return [url for item in value for url in _property_urls(item)]
    return _urls(_render(prop))


def _entry(chunk: Any, name: str, extra: dict) -> dict:
    """Build a chunk, naming the file where the parser named its temp path."""
    text, metadata = chunk.contextualized_text, dict(chunk.metadata)
    if path := metadata.get("file_path"):
        text = text.replace(str(path), name, 1)
        metadata["file_path"] = name
    return {"indexedData": text, "metadata": {**metadata, **extra}}


class NotionDocumentConverter:
    """Convert the reader's page dicts into the indexed document format."""

    def __init__(
        self,
        *,
        max_chunk_tokens: int = 512,
        ocr: bool = True,
        include_attachments: bool = True,
    ) -> None:
        self._max_chunk_tokens = max_chunk_tokens
        self._ocr = ocr
        self._include_attachments = include_attachments
        self._parsing: Any = None

    @property
    def _parser(self) -> Any:
        """Lazy-load ParsingModule to keep CLI startup fast."""
        if self._parsing is None:
            from indexed.parsing import ParsingModule

            self._parsing = ParsingModule(
                ocr=self._ocr, max_tokens=self._max_chunk_tokens
            )
        return self._parsing

    def convert(self, doc: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Yield the one indexed document of a page."""
        from .notion_links import document_links  # it imports this module

        page = doc["page"]
        meta = {
            "sourceId": page["id"],
            "sourceUrl": page["url"],
            "sourceUpdatedAt": page["last_edited_time"],
        }
        relations = doc.get("relations") or {}
        titles = {id: title for pairs in relations.values() for id, title in pairs}
        markdown = doc.get("markdown") or ""
        body = rewrite_tags(markdown, titles)
        comments = [
            (text, comment.get("created_time"))
            for comment in doc.get("comments") or []
            if (text := _scrub(_rich(comment.get("rich_text") or [])).strip())
        ]
        header, parent_url, property_urls = self._header(doc, relations)
        header = _scrub(header)

        links = extract_links(
            "\n".join([body, *(text for text, _ in comments)]),
            parent_url,
            property_urls,
        )
        self._mark_databases(links, page, parent_url, markdown)

        chunks = self._chunk(body, meta)
        for text, created in comments:
            extra = {"commentCreatedAt": created} if created else {}
            chunks += self._chunk(f"Comment:\n\n{text}", {**meta, **extra})
        if self._include_attachments:
            chunks += self._attachments(doc.get("attachments") or [], meta)

        # The chunker can drop a URL (headings do); the header then carries it.
        present = {
            url.rstrip("/")
            for chunk in [header, *(c["indexedData"] for c in chunks)]
            for url in _urls(chunk)
        }
        missing = dict.fromkeys(
            link["url"] for link in links if link["url"].rstrip("/") not in present
        )
        if missing:
            header = "\n".join([header, "Links:", *missing])
        first: dict[str, Any] = {**meta, "links": links} if links else dict(meta)
        head = [
            {"indexedData": piece, "metadata": dict(meta) if i else first}
            for i, piece in enumerate(self._split(header))
        ]

        document = {
            "id": page["id"],
            "url": page["url"],
            "modifiedTime": page["last_edited_time"],
            "text": "\n\n".join(
                filter(None, [header, body, *(text for text, _ in comments)])
            ),
            "chunks": head + chunks,
            "links": document_links(doc, relations),
        }
        # Last line of defence: nothing signed leaves, whatever path it took.
        yield _scrub(document)

    def _header(
        self, doc: dict, relations: Mapping[str, list]
    ) -> tuple[str, Optional[str], dict[str, list[str]]]:
        """Return the header text, the parent URL and the URLs per property."""
        title, lines, urls = "", [], {}
        path = doc.get("parent_path") or []
        parent_id = doc.get("parent_id")
        parent_url = page_url(parent_id) if parent_id else None
        if path:
            lines.append(f"Parent path: {' / '.join(path)}")
        if parent_url:
            lines.append(f"Parent: {_link(path[-1] if path else '', parent_url)}")
        for name, prop in doc["page"].get("properties", {}).items():
            if prop.get("type") == "title":
                title = _plain(prop.get("title") or [])
                continue
            if name in relations:
                found = [page_url(id) for id, _ in relations[name]]
                value = ", ".join(
                    _link(target or "Untitled", url)
                    for url, (_, target) in zip(found, relations[name])
                )
            else:
                value, found = _render(prop), _property_urls(prop)
            if value:
                lines.append(f"{name}: {value}")
                if found:
                    urls[name] = found
        return "\n".join([f"# {title or 'Untitled'}", *lines]), parent_url, urls

    @staticmethod
    def _mark_databases(
        links: list[dict], page: dict, parent_url: Optional[str], markdown: str
    ) -> None:
        """A database URL looks like a page URL; the page's markup tells them apart."""
        ids = set()
        for match in _TAG.finditer(markdown):
            if match["tag"] == "database":
                ids |= {_page_id(url) for url in _urls(match["attrs"])}
        in_database = page.get("parent", {}).get("type") in (
            "database_id",
            "data_source_id",
        )
        for link in links:
            if link["kind"] != "notion_page":
                continue
            if link["ref"] in ids or (in_database and link["url"] == parent_url):
                link["kind"] = "notion_database"

    def _split(self, text: str) -> list[str]:
        """Cut text into windows of 4 characters per token, dropping nothing."""
        limit = self._max_chunk_tokens * 4
        pieces = []
        while len(text) > limit:
            cut = max(text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
            cut = cut + 1 if cut > 0 else limit
            pieces.append(text[:cut])
            text = text[cut:]
        return [*pieces, text] if text else pieces

    def _chunk(self, text: str, meta: dict) -> list[dict]:
        if not text.strip():
            return []
        try:
            parsed = self._parser.parse_bytes(text.encode("utf-8"), "content.md")
        except Exception:
            logger.warning(
                "Failed to parse Notion page {}; using raw text", meta["sourceId"]
            )
        else:
            if parsed.chunks:
                return [_entry(chunk, "content.md", meta) for chunk in parsed.chunks]
        return [{"indexedData": p, "metadata": dict(meta)} for p in self._split(text)]

    def _attachments(self, attachments: list[dict], meta: dict) -> list[dict]:
        chunks = []
        for attachment in attachments:
            filename = attachment.get("filename") or "unknown"
            try:
                data = base64.b64decode(attachment.get("bytes") or "")
                if not data:
                    continue
                data = self._scrub_text(data, filename)
                parsed = self._parser.parse_bytes(data, filename)
            except Exception as error:
                logger.warning("Failed to parse attachment {}: {}", filename, error)
                continue
            extra = {"attachment": filename, **meta}
            chunks += [_entry(chunk, filename, extra) for chunk in parsed.chunks]
        return chunks

    @staticmethod
    def _scrub_text(data: bytes, filename: str) -> bytes:
        """Scrub a text file before chunking can split a signed URL."""
        from indexed.parsing.router import DOCLING_EXTENSIONS

        if Path(filename).suffix.lower() in DOCLING_EXTENSIONS:
            return data
        try:
            return _scrub(data.decode("utf-8")).encode("utf-8")
        except UnicodeDecodeError:
            return data


__all__ = [
    "NotionDocumentConverter",
    "child_ids",
    "extract_links",
    "media_urls",
    "page_url",
    "replace_unknown",
    "rewrite_tags",
]
