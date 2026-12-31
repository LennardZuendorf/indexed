"""Read source-local evidence without opening targets or importing their code."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from indexed.protocols.import_languages import (
    GRAMMAR_ALIASES,
    TEXT_IMPORTS,
    SCRIPT,
    TYPED,
    EXTRA,
)
from indexed.protocols.links import FileDeclaration, Proof, Relation
from indexed.utils.link_prose import html_prose, prose
from indexed.utils.links import QUOTE_LIMIT

if TYPE_CHECKING:
    from tree_sitter import Node

HTML = frozenset({".html", ".htm"})
MARKDOWN = frozenset({".md", ".markdown", ".mdx"})
PROSE = MARKDOWN | HTML | {".txt", ".rst"}

TEXT_SOURCES = PROSE | TEXT_IMPORTS | frozenset(GRAMMAR_ALIASES)

# Explicit path segments only. Exclude URL tails and ordinary ratios like 1/2.
_NETWORK_URL = re.compile(r"//\S+")
_PATH = re.compile(
    r"""(?<![^\s('"\[{`])((?:/|[\w.%+@-]+/)(?:[\w.%+@-]+/)*[\w.%+@-]++)"""
    r"""(?:[?#][^\s)'"\]}`]*+)?"""
    r"""(?=[)'"\]}`]*[.,;:!?]*(?:\s|$))"""
)


def _paths(text: str, line: int) -> Iterator[tuple[Relation, str, int]]:
    for offset, row in enumerate(text.splitlines()):
        # Keep the slashes so a malformed path never becomes a shorter one.
        for match in _PATH.finditer(_NETWORK_URL.sub("//", row)):
            path = match[1].rstrip(".")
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
    source: bytes, root: Node, suffix: str
) -> Iterator[tuple[Relation, str, int]]:
    def value(node: Node) -> str:
        return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    from . import web_imports, native_imports, package_imports

    if suffix in {".ts", ".tsx", ".js", ".jsx"}:
        imports = web_imports.for_tree(root)
    elif suffix in {".java", ".go"}:
        imports = package_imports.imports
    elif suffix in {".c", ".cpp", ".h", ".rs"}:
        imports = native_imports.collector(root)
    else:
        imports = None
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.named_children))
        if node.type in {"comment", "line_comment", "block_comment"}:
            yield from _paths(value(node), node.start_point.row)
        elif imports is not None:
            for target, row in imports(node):
                yield "imports", target, row
        elif (
            suffix == ".py"
            and node.type in {"import_statement", "import_from_statement"}
            and not node.has_error
        ):
            module = node.child_by_field_name("module_name")
            if module:
                # Even in "from . import x", x can be an attribute of the package.
                yield "imports", "".join(value(module).split()), module.start_point.row
                continue
            for name in node.children_by_field_name("name"):
                name = name.child_by_field_name("name") or name
                yield (
                    "imports",
                    "".join(value(name).split()),
                    name.start_point.row,
                )


def _text_imports(text: str, suffix: str) -> Iterator[tuple[Relation, str, int]]:
    if suffix in SCRIPT:
        from .script_imports import imports
    elif suffix in TYPED:
        from .typed_imports import imports
    elif suffix in EXTRA:
        from .extra_imports import imports
    else:
        from .common_imports import imports

    for name, row in imports(text, suffix):
        if name and 0 <= row:
            yield "imports", name, row


def extract(
    path: Path, source: bytes, root: Node | None = None
) -> tuple[FileDeclaration, ...]:
    """Record each distinct target, relation and line before chunk conversion."""
    suffix = path.suffix.lower()
    if root is None and suffix in GRAMMAR_ALIASES:
        from tree_sitter import Parser
        from .code_chunker import _get_language, LANGUAGE_MAP

        suffix = GRAMMAR_ALIASES[suffix]
        root = Parser(_get_language(LANGUAGE_MAP[suffix])).parse(source).root_node
    if root is None and suffix not in PROSE and suffix not in TEXT_IMPORTS:
        return ()
    try:
        text = source.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ()
    if root is not None:
        facts = _code(source, root, suffix)
    elif suffix in TEXT_IMPORTS:
        facts = _text_imports(text, suffix)
    else:
        facts = _documents(text, suffix)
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
