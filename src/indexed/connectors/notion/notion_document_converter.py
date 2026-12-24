"""Turn a Notion page into indexed chunks and record the links it holds."""

from __future__ import annotations

import base64
import html
import re
from typing import Any, Iterator, Mapping, Optional
from urllib.parse import quote, unquote, urlsplit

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
_IMAGE = re.compile(
    r'!\[([^\]]*)\]\(\s*((?:[^()\s]|\([^()\s]*\))+)(?:\s+"[^"]*")?\s*\)'
)
_MD_LINK = re.compile(r"\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)")
_FENCE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\1[ \t]*$")
_URL = re.compile(r"""https?://(?:[^\s<>()\[\]"'`|\\]|\([^\s<>()]*\))+""")
_GITHUB = re.compile(r"/([\w.-]+)/([\w.-]+)/(issues|pull)/(\d+)(?:/|$)")


def page_url(id: str) -> str:
    """Return the id form of a page URL, which a rename does not change."""
    return f"https://www.notion.so/{normalize_id(id).replace('-', '')}"


def _page_id(url: str) -> Optional[str]:
    try:
        return normalize_id(url)
    except ValueError:
        return None


def _link(label: str, url: str) -> str:
    label = " ".join(label.replace("[", "").replace("]", "").split())
    if not url.startswith(("http://", "https://")):
        return label
    url = quote(url, safe=":/?#@!$&'*+,;=%-._~")
    return f"[{label or url}]({url})"


def _media(label: str, url: str) -> str:
    # A query string marks a signed URL: keep the name, never the URL.
    if "?" not in url:
        return _link(label, url)
    return label.strip() or unquote(url.split("?")[0].rsplit("/", 1)[-1])


def rewrite_tags(markdown: str, titles: Mapping[str, str]) -> str:
    """Rewrite Notion's tags as Markdown links, which survive chunking."""

    def tag(match: re.Match) -> str:
        attrs = {
            name: html.unescape(double or single)
            for name, double, single in _ATTR.findall(match["attrs"])
        }
        url = attrs.get("url") or attrs.get("source") or attrs.get("src") or ""
        inner = _MD_LINK.sub(r"\1", rewrite(match["inner"] or ""))
        label = re.sub(r"<[^>]*>", "", inner).strip()
        label = label or titles.get(_page_id(url) or "", "") or attrs.get("alt", "")
        return (_media if match["tag"] in _MEDIA else _link)(label, url)

    def rewrite(text: str) -> str:
        text = _IMAGE.sub(lambda m: _media(m[1], m[2]), text)
        return _TAG.sub(tag, text)

    # Fenced code is quoted text, not Notion markup.
    parts, start = [], 0
    for fence in _FENCE.finditer(markdown):
        parts += [rewrite(markdown[start : fence.start()]), fence[0]]
        start = fence.end()
    return "".join([*parts, rewrite(markdown[start:])])


def _urls(text: str) -> list[str]:
    return [url.rstrip(".,;:!?*_~}") for url in _URL.findall(text)]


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
        {"url": url, "via": via, **_classify(url)} for url, via in dict.fromkeys(found)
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
        case "number" | "string" | "url" | "email" | "phone_number":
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
            if (text := _rich(comment.get("rich_text") or []).strip())
        ]
        header, parent_url, property_urls = self._header(doc, relations)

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

        yield {
            "id": page["id"],
            "url": page["url"],
            "modifiedTime": page["last_edited_time"],
            "text": "\n\n".join(
                filter(None, [header, body, *(text for text, _ in comments)])
            ),
            "chunks": head + chunks,
        }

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
                value = ", ".join(
                    _link(target or "Untitled", page_url(id))
                    for id, target in relations[name]
                )
            else:
                value = _render(prop)
            if value:
                lines.append(f"{name}: {value}")
                if found := _urls(value):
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
                return [
                    {
                        "indexedData": chunk.contextualized_text,
                        "metadata": {**chunk.metadata, **meta},
                    }
                    for chunk in parsed.chunks
                ]
        return [{"indexedData": p, "metadata": dict(meta)} for p in self._split(text)]

    def _attachments(self, attachments: list[dict], meta: dict) -> list[dict]:
        chunks = []
        for attachment in attachments:
            filename = attachment.get("filename") or "unknown"
            try:
                data = base64.b64decode(attachment.get("bytes") or "")
                if not data:
                    continue
                parsed = self._parser.parse_bytes(data, filename)
            except Exception as error:
                logger.warning("Failed to parse attachment {}: {}", filename, error)
                continue
            chunks += [
                {
                    "indexedData": chunk.contextualized_text,
                    "metadata": {**chunk.metadata, "attachment": filename, **meta},
                }
                for chunk in parsed.chunks
            ]
        return chunks


__all__ = [
    "NotionDocumentConverter",
    "extract_links",
    "page_url",
    "rewrite_tags",
]
