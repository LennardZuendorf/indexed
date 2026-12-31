"""Static JavaScript and TypeScript module specifiers in a Tree-sitter tree."""

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node


def _imports(node: Node) -> Iterator[tuple[str, int]]:
    if node.type in {"import_statement", "export_statement", "import_require_clause"}:
        source = node.child_by_field_name("source")
    elif node.type == "call_expression":
        callee = node.child_by_field_name("function")
        args = node.child_by_field_name("arguments")
        if (
            not callee
            or callee.type not in {"identifier", "import"}
            or callee.text not in (b"require", b"import")
            or not args
        ):
            return
        source = next((arg for arg in args.named_children if not arg.is_extra), None)
    else:
        return
    if node.has_error or not source or source.type not in {"string", "template_string"}:
        return
    # Ignore substitutions and escapes rather than binding a partial path.
    if any(part.type != "string_fragment" for part in source.named_children):
        return
    target = (source.text or b"")[1:-1].decode("utf-8")
    if target:
        yield target, source.start_point.row


_FUNCTIONS = {
    "function_declaration",
    "function_expression",
    "generator_function",
    "generator_function_declaration",
    "arrow_function",
    "method_definition",
}
_BLOCKS = {
    "statement_block",
    "for_statement",
    "for_in_statement",
    "switch_body",
    "catch_clause",
}


def _binds_require(pattern: Node | None) -> bool:
    """Follow binding positions only, skipping property keys and initializers."""
    pending = [pattern]
    while pending:
        node = pending.pop()
        if not node:
            continue
        field = node.child_by_field_name
        match node.type:
            case (
                "identifier"
                | "shorthand_property_identifier_pattern"
                | "type_identifier"
            ):
                if node.text == b"require":
                    return True
            case (
                "formal_parameters"
                | "array_pattern"
                | "object_pattern"
                | "rest_pattern"
                | "import_clause"
                | "namespace_import"
                | "named_imports"
                | "import_require_clause"
            ):
                pending.extend(node.named_children)
            case "import_specifier":
                if not any(child.type == "type" for child in node.children):
                    pending.append(field("alias") or field("name"))
            case "required_parameter" | "optional_parameter":
                pending.append(field("pattern"))
            case "pair_pattern":
                pending.append(field("value"))
            case "assignment_pattern" | "object_assignment_pattern":
                pending.append(field("left"))
    return False


def for_tree(root: Node) -> Callable[[Node], Iterator[tuple[str, int]]]:
    """Collect bindings once, including declarations after a call in the same scope."""
    if b"require" not in (root.text or b""):
        return _imports

    parents = [0]
    masked: set[int] = set()
    calls: dict[int, int] = {}
    pending = [(root, 0, 0)]
    while pending:
        node, block, function = pending.pop()
        kind = node.type
        field = node.child_by_field_name
        if kind in {
            "function_declaration",
            "generator_function_declaration",
            "class_declaration",
        } and _binds_require(field("name")):
            masked.add(block)
        if kind in _FUNCTIONS or kind in _BLOCKS:
            parents.append(block)
            block = len(parents) - 1
            if kind in _FUNCTIONS:
                function = block
            if (
                kind == "for_in_statement"
                and (declaration := field("kind"))
                and _binds_require(field("left"))
            ):
                masked.add(function if declaration.type == "var" else block)
            if _binds_require(field("parameter") or field("parameters")):
                masked.add(block)
            if kind in {"function_expression", "generator_function"} and _binds_require(
                field("name")
            ):
                masked.add(block)
        elif kind in {"variable_declaration", "lexical_declaration"}:
            if any(
                _binds_require(d.child_by_field_name("name"))
                for d in node.named_children
            ):
                masked.add(function if kind == "variable_declaration" else block)
        elif kind == "import_statement":
            if not any(c.type == "type" for c in node.children) and any(
                _binds_require(c) for c in node.named_children
            ):
                masked.add(block)
        elif kind == "call_expression":
            callee = field("function")
            if callee and callee.type == "identifier" and callee.text == b"require":
                calls[node.id] = block
        pending.extend((child, block, function) for child in node.named_children)

    for scope, parent in enumerate(parents):
        if parent in masked:
            masked.add(scope)

    def imports(node: Node) -> Iterator[tuple[str, int]]:
        if calls.get(node.id) not in masked:
            yield from _imports(node)

    return imports
