"""Read source-local evidence without opening targets or importing their code."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from indexed.protocols.links import FileDeclaration, Proof, Relation
from indexed.utils.link_prose import html_prose, prose
from indexed.utils.links import QUOTE_LIMIT

if TYPE_CHECKING:
    from tree_sitter import Node

HTML = frozenset({".html", ".htm"})
MARKDOWN = frozenset({".md", ".markdown", ".mdx"})
PROSE = MARKDOWN | HTML | {".txt", ".rst"}

# Explicit path segments only. Exclude URL tails and ordinary ratios like 1/2.
_NETWORK_URL = re.compile(r"//\S+")
_PATH = re.compile(r"(?<![\w./:\\-])(?:/|[\w.-]+/)(?:[\w.-]+/)*[\w.-]+(?![\w/])")


def _paths(text: str, line: int) -> Iterator[tuple[Relation, str, int]]:
    for offset, row in enumerate(text.splitlines()):
        for match in _PATH.finditer(_NETWORK_URL.sub(" ", row)):
            path = match[0].rstrip(".")
            if not path.endswith("/") and not path.replace("/", "").isdigit():
                yield "references", path, line + offset


def _documents(text: str, suffix: str) -> Iterator[tuple[Relation, str, int]]:
    pieces = html_prose(text) if suffix in HTML else prose(text, suffix in MARKDOWN)
    for piece in pieces:
        if not piece.is_link:
            yield from _paths(piece.value, piece.line)
            continue
        target = piece.value.strip()
        try:
            url = urlsplit(target)
        except ValueError:
            continue
        if (
            url.path
            and not url.scheme
            and not url.netloc
            and not target.startswith("//")
        ):
            yield "links", target, piece.line


def _code(
    source: bytes, root: Node, python: bool
) -> Iterator[tuple[Relation, str, int]]:
    def value(node: Node) -> str:
        return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.named_children))
        if node.type in {"comment", "line_comment", "block_comment"}:
            yield from _paths(value(node), node.start_point.row)
        elif (
            python
            and node.type in {"import_statement", "import_from_statement"}
            and not node.has_error
        ):
            module = node.child_by_field_name("module_name")
            prefix = "".join(value(module).split()) if module else ""
            if prefix.strip("."):
                yield "imports", prefix, node.start_point.row
                continue
            for name in node.children_by_field_name("name"):
                name = name.child_by_field_name("name") or name
                yield (
                    "imports",
                    prefix + "".join(value(name).split()),
                    name.start_point.row,
                )


def extract(
    path: Path, source: bytes, root: Node | None = None
) -> tuple[FileDeclaration, ...]:
    """Record each distinct target, relation and line before chunk conversion."""
    suffix = path.suffix.lower()
    if root is None and suffix not in PROSE:
        return ()
    try:
        text = source.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ()
    facts = (
        _code(source, root, suffix == ".py")
        if root is not None
        else _documents(text, suffix)
    )
    lines = text.split("\n")
    uri = path.absolute().as_uri()
    found: dict[FileDeclaration, None] = {}
    for relation, target, row in facts:
        quote = lines[row].strip() if row < len(lines) else ""
        proof = Proof(
            "text",
            relation,
            f"{uri}#L{row + 1}",
            quote[:QUOTE_LIMIT],
            len(quote) > QUOTE_LIMIT,
        )
        found[FileDeclaration(relation, target, proof)] = None
    return tuple(found)
