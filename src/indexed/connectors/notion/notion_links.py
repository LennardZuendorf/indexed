"""The knowledge-graph links a Notion page records."""

import re
from typing import Iterator, Mapping, Optional

from indexed.protocols.links import (
    NodeKey,
    Proof,
    Reference,
    link_record,
)
from indexed.utils.links import extract_references, normalise_url

from .notion_document_converter import (
    _FENCE,
    _TAG,
    _attrs,
    _destination,
    _plain,
    _property_urls,
    _scrub,
    _signed,
    _tag_url,
    page_url,
)

# Unlike the chunk rewriter's, a label here also takes escaped brackets.
_LABEL_PART = re.compile(r"\\.|[^\[\]\\\n]+|\[[^\[\]\n]*\]")


def _target(url: str) -> str:
    """Spell a destination as a bare URL; empty if it is not a web link."""
    if url.startswith("/"):
        url = f"https://www.notion.so{url}"
    if not url.lower().startswith(("http://", "https://")):
        return ""
    return url.replace(" ", "%20")


def _link_heads(text: str) -> Iterator[tuple[int, bool, int]]:
    """Yield ``(start, is_image, end)`` of each ``[label](``, in one pass."""
    dead: set[int] = set()  # label positions that never reach ``](``
    done = 0
    for opening in re.finditer(r"\[", text):
        start = opening.start()
        if start < done:
            continue
        index, seen = start + 1, []
        while index not in dead:
            seen.append(index)
            part = _LABEL_PART.match(text, index)
            if not part:
                break
            index = part.end()
        if index in dead or not text.startswith("](", index):
            dead.update(seen)
            continue
        image = start > done and text[start - 1] == "!"
        done = index + 2
        yield start - image, image, done


def _without_labels(markdown: str) -> str:
    """Keep link targets and drop their text and all code, line for line."""

    def lines(text: str) -> str:
        return "\n" * text.count("\n")

    def tag(match: re.Match) -> str:
        return f" {_target(_tag_url(_attrs(match)))} {lines(match[0])}"

    text = _TAG.sub(tag, _FENCE.sub(lambda m: lines(m[0]), markdown))
    parts, position = [], 0
    for start, image, end in _link_heads(text):
        found = _destination(text, end)
        if found and start >= position:
            url = "" if image else _target(found[0])
            parts += [text[position:start], f" {url} "]
            position = found[1]
    return "".join([*parts, text[position:]])


def _rich_texts(rich: list[dict]) -> tuple[str, str]:
    """Return rich text to scan, without link labels, and whole, to quote."""
    scanned = []
    for item in rich:
        text, href = item.get("plain_text", ""), item.get("href")
        scanned.append(f" {_target(href)} " + "\n" * text.count("\n") if href else text)
    return _scrub("".join(scanned)), _scrub(_plain(rich))


def document_links(doc: dict, relations: Mapping[str, list]) -> dict:
    """Return ``document["links"]`` for one of the reader's page dicts."""
    page = doc["page"]
    url = page["url"]
    normal = normalise_url(url)
    source = NodeKey("url", "", normal or url)
    # Relations and page mentions name a page by id, which a rename keeps.
    own = {source, NodeKey("url", "", page_url(page["id"]))}

    title: Optional[str] = None
    texts: list[tuple[str, str, str]] = []
    refs: list[Reference] = []
    for name, prop in page.get("properties", {}).items():
        kind = prop.get("type")
        if kind == "title":
            title = _plain(prop.get("title") or [])
        if kind in ("title", "rich_text"):
            texts.append((name, *_rich_texts(prop.get(kind) or [])))
        elif name in relations:
            refs += [
                Reference(
                    source,
                    "mentions",
                    NodeKey("url", "", page_url(id)),
                    Proof("api", name, url, "", False),
                )
                for id, _ in relations[name]
            ]
        else:
            # A URL with spaces is only whole here, so it is judged here.
            urls = [u for u in _property_urls(prop) if not _signed(u)]
            texts.append((name, "\n".join(map(_target, urls)), "\n".join(urls)))
    body = doc.get("markdown") or ""
    # Scrubbing turns a signed link into its label, so labels are dropped first.
    texts.append(("body", _scrub(_without_labels(body)), _scrub(body)))
    texts += [
        ("comment", *_rich_texts(comment.get("rich_text") or []))
        for comment in doc.get("comments") or []
    ]
    refs += [
        ref
        for field, scanned, original in texts
        for ref in extract_references(
            scanned,
            source=source,
            field=field,
            locator=url,
            repo=None,
            quote_from=original,
        )
    ]
    return link_record(
        source,
        title=title,
        url=url,
        updated_at=page["last_edited_time"],
        keys=(source, NodeKey("url", "", page_url(page["id"]))),
        refs=[ref for ref in refs if ref.target not in own],
    )


__all__ = ["document_links"]
