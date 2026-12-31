"""Read literal C includes and Rust module paths from Tree-sitter nodes."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8")


def _inline(node: Node) -> list[str]:
    parts = []
    while parent := node.parent:
        node = parent
        if node.type == "mod_item" and (name := node.child_by_field_name("name")):
            parts.append(_text(name))
    return parts[::-1]


def _module(node: Node) -> Iterator[tuple[str, int]]:
    if node.child_by_field_name("body"):
        return
    name = node.child_by_field_name("name")
    if not name:
        return
    previous = node.prev_named_sibling
    while previous and previous.type in {
        "attribute_item",
        "line_comment",
        "block_comment",
    }:
        if previous.type == "attribute_item":
            attr = next(
                (
                    child
                    for child in previous.named_children
                    if child.type == "attribute"
                ),
                None,
            )
            if attr and attr.named_children and _text(attr.named_children[0]) == "path":
                path = attr.child_by_field_name("value")
                if (
                    path
                    and path.type in {"string_literal", "raw_string_literal"}
                    and not _inline(node)
                ):
                    literal = _text(path).strip("#").removeprefix("r").lstrip("#")
                    yield f"mod {_text(name)} {literal}", path.start_point.row
                return
        previous = previous.prev_named_sibling
    yield "mod " + "::".join([*_inline(node), _text(name)]), name.start_point.row


def _use(argument: Node, inline: list[str]) -> Iterator[tuple[str, int]]:
    # Each leaf of a grouped use has its own proof line.
    pending = [(argument, "")]
    while pending:
        node, prefix = pending.pop()
        if node.type == "scoped_use_list":
            path = node.child_by_field_name("path")
            if path:
                prefix += "".join(_text(path).split()) + "::"
            elif _text(node).startswith("::"):
                prefix = "::"
            node = node.child_by_field_name("list") or node
        if node.type == "use_list":
            pending.extend((child, prefix) for child in reversed(node.named_children))
            continue
        if node.type == "use_as_clause":
            node = node.child_by_field_name("path") or node
        if node.type in {"line_comment", "block_comment"}:
            continue
        suffix = "".join(_text(node).split())
        if suffix in {"self", "*"} and prefix:
            target = prefix[:-2]
        else:
            target = prefix + suffix.removesuffix("::*")
        if inline and target.startswith(("self::", "super::")):
            rest = target.removeprefix("self::")
            parents = inline.copy()
            while parents and rest.startswith("super::"):
                parents.pop()
                rest = rest.removeprefix("super::")
            if not rest.startswith("super::"):
                rest = "::".join(["self", *parents, rest])
            target = rest
        yield target, node.start_point.row


def _imports(node: Node) -> Iterator[tuple[str, int]]:
    """Yield the static import target and its zero-based row."""
    if node.has_error:
        return
    if node.type == "preproc_include":
        path = node.child_by_field_name("path")
        if path and path.type in {"string_literal", "system_lib_string"}:
            yield _text(path), path.start_point.row
    elif node.type == "mod_item":
        yield from _module(node)
    elif node.type == "use_declaration":
        if argument := node.child_by_field_name("argument"):
            yield from _use(argument, _inline(node))
    elif node.type == "extern_crate_declaration":
        if name := node.child_by_field_name("name"):
            yield "::" + _text(name), name.start_point.row


def _extern_crates(scope: Node) -> dict[str, str]:
    bindings = {}
    for item in scope.named_children:
        if item.type != "extern_crate_declaration" or item.has_error:
            continue
        name = item.child_by_field_name("name")
        if name:
            alias = item.child_by_field_name("alias") or name
            bindings[_text(alias)] = _text(name)
    return bindings


def collector(root: Node) -> Callable[[Node], Iterator[tuple[str, int]]]:
    """Collect extern bindings once per Rust scope, regardless of item order."""
    if root.type != "source_file":
        return _imports
    scopes = {root: _extern_crates(root)}

    def collect(node: Node) -> Iterator[tuple[str, int]]:
        if node.type != "use_declaration":
            yield from _imports(node)
            return
        for target, row in _imports(node):
            head, _, tail = target.partition("::")
            scope = node.parent
            while scope:
                if scope.type in {"block", "declaration_list", "source_file"}:
                    if scope not in scopes:
                        scopes[scope] = _extern_crates(scope)
                    if crate := scopes[scope].get(head):
                        target = "::" + crate + ("::" + tail if tail else "")
                        break
                scope = scope.parent
            yield target, row

    return collect
