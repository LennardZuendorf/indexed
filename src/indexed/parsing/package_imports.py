"""Static Go package paths and Java type imports from the existing parse."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node


def imports(node: Node) -> Iterator[tuple[str, int]]:
    if node.type == "import_spec" and not node.has_error:
        path = node.child_by_field_name("path")
        if path and path.text:
            name = path.text[1:-1].decode()
            if name and not any(c.isspace() or c in '\\:"\x00' for c in name):
                yield name, path.start_point.row
    elif node.type == "import_declaration" and not node.has_error:
        # Go uses the same declaration name but records each path on import_spec.
        for child in node.named_children:
            if child.type in {"identifier", "scoped_identifier"}:
                yield from _java(node, child)
                break


def _java(node: Node, target: Node) -> Iterator[tuple[str, int]]:
    wildcard = any(c.type == "asterisk" for c in node.named_children)
    static = any(c.type == "static" for c in node.children)
    if static and not wildcard:
        owner = target.child_by_field_name("scope")
        if owner is None:
            return
        target = owner
    # Reading only identifiers leaves out comments between the components.
    parts = []
    row = target.end_point.row
    while target.type == "scoped_identifier":
        name = target.child_by_field_name("name")
        parent = target.child_by_field_name("scope")
        if not name or not name.text or not parent:
            return
        parts.append(name.text.decode())
        target = parent
    if target.text:
        parts.append(target.text.decode())
        suffix = ".*" if wildcard and not static else ""
        yield ".".join(reversed(parts)) + suffix, row
