"""The "This line" hover section: ``indexed.trail/1`` as Markdown or plain text.

Titles, URLs, paths and collection names come from indexed content, so all of
them are untrusted here. Contracts: docs/spec/features/knowledge-graph/design.md.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import re
import unicodedata
from typing import Any
from urllib.parse import quote, urlsplit

from loguru import logger

from indexed.core.engine import edge_label, proof_summary
from indexed.protocols.links import parse_node_id

#: ``(document uri, one-based line) -> indexed.trail/1``; ``None``: nothing to add.
TrailFor = Callable[[str, int], "dict[str, Any] | None"]

#: A hover is a glance; `indexed index trail` prints the rest.
MAX_HOPS = 12
MAX_GAPS = 8
MAX_TEXT = 120

# Includes ``.``, ``:`` and ``@`` so that bare addresses are not linked either.
_MARKUP = re.compile(r"([\\`*_{}\[\]<>()#+\-.!|~&$:@])")


def _clean(value: object, limit: int = MAX_TEXT) -> str:
    """One line without control or bidirectional characters, bounded."""
    line = " ".join(str(value).split())
    line = "".join(c for c in line if not unicodedata.category(c).startswith("C"))
    return line if len(line) <= limit else line[:limit].rstrip() + "…"


def _web_url(url: object) -> str | None:
    """``url`` made safe as a link target; only ``http(s)`` with a host."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return quote(url, safe=":/?#[]@!$&'*+,;=%-._~")


def _short_name(node_id: str) -> str:
    key = parse_node_id(node_id)
    if key.kind == "file" and key.namespace == "local":
        return Path(key.id).name  # the absolute path says nothing on hover
    if key.kind == "commit":
        return key.id[:7]
    if key.kind == "item":
        repository = key.namespace.removeprefix("github.com/")
        return f"{repository}#{key.id}"
    return key.id


class _Section:
    def __init__(self, nodes: dict[str, Any], markdown: bool) -> None:
        self.nodes = nodes
        self.markdown = markdown
        self.described: set[str] = set()

    def text(self, value: object) -> str:
        cleaned = _clean(value)
        return _MARKUP.sub(r"\\\1", cleaned) if self.markdown else cleaned

    def detail(self, value: str) -> str:
        """A gap detail; its `commands` stay code spans, which render inert."""
        # A detail names a collection twice and carries a remedy, so it gets more room.
        cleaned = _clean(value, 8 * MAX_TEXT)
        if not self.markdown:
            return cleaned
        parts = cleaned.split("`")
        if len(parts) % 2 == 0:  # unbalanced: no span can be trusted
            return _MARKUP.sub(r"\\\1", "".join(parts))
        return "".join(
            f"`{part}`" if index % 2 else _MARKUP.sub(r"\\\1", part)
            for index, part in enumerate(parts)
        )

    def node(self, node_id: str) -> str:
        """A linked name; title and state the first time only."""
        node = self.nodes.get(node_id) or {}
        name = _short_name(node_id)
        url = _web_url(node.get("url"))
        label = self.text(name)
        if url:
            label = f"[{label}]({url})" if self.markdown else f"{label} <{url}>"
        if node_id in self.described:
            return label
        self.described.add(node_id)
        title = node.get("title")
        if title and title != name:
            label += f" {self.text(title)}"
        state = node.get("state")
        if state and state != "unknown":
            label += f" ({self.text(state)})"
        return label

    def proof(self, hop: dict[str, Any]) -> str:
        """What states the hop: a field or a short quote, then where it is stated."""
        fields, quote, source = proof_summary(hop.get("proofs") or [])
        proofs = hop.get("proofs") or []
        if quote and any(p.get("kind") == "text" for p in proofs):
            said = f'"{self.text(quote)}"'
        else:
            said = self.text(fields) if fields else ""
        source = source or (self.nodes.get(hop["from"]) or {}).get("url") or ""
        if url := _web_url(source):
            where = f"[source]({url})" if self.markdown else url
        elif source.startswith("commit "):
            where = self.text(source[: len("commit ") + 7])
        else:
            where = self.text(source) if source else ""
        shown = " · ".join(filter(None, (said, where)))
        return f" — {shown}" if shown else ""

    def hop(self, hop: dict[str, Any]) -> str:
        return self._claim(hop) + self.proof(hop)

    def _claim(self, hop: dict[str, Any]) -> str:
        source, relation, target = hop["from"], hop["relation"], hop["to"]
        if relation == "last_changed":
            return f"Last changed in {self.node(target)}"
        if relation == "merged_as":
            return f"Merged by {self.node(source)}"
        if relation == "contains_commit":
            return f"Listed by {self.node(source)}"
        verb = edge_label(self.nodes, hop)
        return f"{self.node(source)} {self.text(verb)} {self.node(target)}"

    def gaps(self, gaps: list[dict[str, Any]]) -> list[str]:
        """One line per reason, those about this walk first."""
        grouped: dict[tuple[str, str, str | None], list[str]] = {}
        for found in sorted(gaps, key=lambda g: g.get("at") is None):
            key = found["code"], found["detail"], found.get("collection")
            places = grouped.setdefault(key, [])
            if found.get("at"):
                places.append(found["at"])
        lines = []
        for (code, detail, collection), places in grouped.items():
            name = f"`{code}`" if self.markdown else code
            line = f"Gap {name}: {self.detail(detail)}"
            if collection:
                line += f" (collection {self.text(collection)})"
            if places:
                line += " at " + ", ".join(
                    self.text(_short_name(place)) for place in places[:3]
                )
                if len(places) > 3:
                    line += f" and {len(places) - 3} more"
            lines.append(line)
        return lines


def _cut(lines: list[str], limit: int) -> list[str]:
    if len(lines) <= limit:
        return lines
    return [
        *lines[:limit],
        f"{len(lines) - limit} more, see `indexed index trail`",
    ]


def history_markdown(trail: dict, *, line: int, content_format: str) -> str:
    """The section for one-based ``line``; plain text unless ``markdown``."""
    markdown = content_format == "markdown"
    section = _Section(trail["nodes"], markdown)
    heading = "**This line**" if markdown else "This line"
    items = _cut([section.hop(hop) for hop in trail["hops"]], MAX_HOPS)
    items += _cut(section.gaps(trail["gaps"]), MAX_GAPS)
    body = "\n".join(f"- {item}" for item in items)
    return f"{heading} · line {line} of the saved file\n\n{body}"


def _as_markup(contents: Any, content_format: str) -> tuple[str, str]:
    """``(kind, value)`` of any of LSP's three hover content shapes."""
    if isinstance(contents, str):
        return "markdown", contents
    if isinstance(contents, list):
        parts = [_as_markup(part, content_format)[1] for part in contents]
        return "markdown", "\n\n".join(parts)
    if "kind" in contents:
        return contents["kind"], contents["value"]
    body = contents["value"]
    longest = max((len(run) for run in re.findall(r"`+", body)), default=0)
    fence = "`" * max(3, longest + 1)
    return "markdown", f"{fence}{contents.get('language', '')}\n{body}\n{fence}"


def with_history(
    hover: Any,
    trail_for: TrailFor | None,
    uri: str,
    position: Any,
    content_format: str,
) -> Any:
    """``hover`` with the section for the zero-based ``position`` appended.

    The card is returned unchanged when there is no history to show.
    """
    line = position.get("line") if isinstance(position, dict) else None
    if trail_for is None or type(line) is not int or line < 0:
        return hover
    try:
        trail = trail_for(uri, line + 1)
        if trail is None:
            return hover
        kind, card = content_format, ""
        if hover and hover.get("contents"):
            kind, card = _as_markup(hover["contents"], content_format)
        value = history_markdown(trail, line=line + 1, content_format=kind)
        if card:
            rule = "\n\n---\n\n" if kind == "markdown" else "\n\n"
            value = card + rule + value
        return {**(hover or {}), "contents": {"kind": kind, "value": value}}
    except Exception as error:  # noqa: BLE001 - history must not cost the card
        logger.warning(f"Line history unavailable: {error!r}")
        return hover


def buffer_differs(path: Path, buffer: str | None) -> bool:
    """Whether the editor's open ``buffer`` is not what is saved at ``path``."""
    if buffer is None:
        return False
    try:
        saved = path.read_bytes().decode("utf-8-sig")
    except OSError, UnicodeDecodeError:
        return True
    return saved != buffer.removeprefix("\ufeff")


def hover_format(capabilities: Any) -> str:
    """The client's preferred hover content format."""
    try:
        formats = capabilities["textDocument"]["hover"]["contentFormat"]
        return next(f for f in formats if f in ("markdown", "plaintext"))
    except KeyError, TypeError, StopIteration:
        return "markdown"


__all__ = [
    "TrailFor",
    "buffer_differs",
    "history_markdown",
    "hover_format",
    "with_history",
]
