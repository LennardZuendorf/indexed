"""Bounded semantic navigation using the caller's scoped language session."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import asdict
from typing import TYPE_CHECKING, Any
from pathlib import Path

from indexed.protocols.navigation import NavigationEdge, workspace_path

if TYPE_CHECKING:
    from indexed.protocols.developer import CheckoutContext

_Request = Callable[[str, dict[str, Any]], Any]
_RELATIONS = {
    "definition",
    "declaration",
    "implementation",
    "typeDefinition",
    "references",
    "import",
    "containment",
    "incomingCalls",
    "outgoingCalls",
}


def _key(position: dict) -> tuple[int, int]:
    values = (position["line"], position["character"])
    if any(type(n) is not int or n < 0 for n in values):
        raise ValueError("Expected zero-based UTF-16 position")
    return values


def _enclosing(symbols: list, position: dict) -> Iterator[dict]:
    for symbol in symbols:
        bounds = symbol.get("range") or symbol["location"]["range"]
        if _key(bounds["start"]) <= _key(position) < _key(bounds["end"]):
            yield from _enclosing(symbol.get("children", []), position)
            yield symbol


def _import_origin(file: Path, position: dict) -> bool:
    """Only import syntax can turn a provider definition into an import edge."""
    from indexed.parsing.code_chunker import _get_language, GRAMMAR_OVERRIDES

    language = {
        ".py": "python",
        ".pyi": "python",
        ".ts": "typescript",
        ".tsx": "typescript",
    }.get(file.suffix)
    if language is None:
        return False
    try:
        from tree_sitter import Parser

        parser = Parser(_get_language(language, GRAMMAR_OVERRIDES.get(file.suffix)))
        source = file.read_text(encoding="utf-8")
        line, units = _key(position)
        encoded = source.split("\n")[line].encode("utf-16-le")
        if units * 2 >= len(encoded):
            return False
        prefix = encoded[: units * 2].decode("utf-16-le")
        byte = len(prefix.encode("utf-8"))
        tree = parser.parse(source.encode("utf-8"))
    except (OSError, ImportError, UnicodeError, IndexError, ValueError):
        return False
    node = tree.root_node.descendant_for_point_range((line, byte), (line, byte + 1))
    if not node or node.type not in {
        "identifier",
        "type_identifier",
        "string_fragment",
    }:
        return False
    while node:
        if node.type in {"import_statement", "import_from_statement"}:
            return not node.has_error
        if node.type == "export_statement":
            return not node.has_error and node.child_by_field_name("source") is not None
        node = node.parent
    return False


def _neighbors(
    request: _Request, point: dict, relation: str, check: Callable[[str], None]
) -> Iterator[dict]:
    document = {"uri": point["uri"]}
    pos = {"line": point["line"], "character": point["character"]}
    params: dict[str, Any] = {"textDocument": document, "position": pos}
    if relation == "containment":
        symbols = request("textDocument/documentSymbol", {"textDocument": document})
        yield from _enclosing(symbols or [], pos)
    elif relation in {"incomingCalls", "outgoingCalls"}:
        side = "from" if relation == "incomingCalls" else "to"
        for item in request("textDocument/prepareCallHierarchy", params) or []:
            check(item["uri"])
            for call in request("callHierarchy/" + relation, {"item": item}) or []:
                yield call[side]
    else:
        if relation == "references":
            params["context"] = {"includeDeclaration": False}
        method = "definition" if relation == "import" else relation
        answer = request("textDocument/" + method, params)
        if answer:
            yield from answer if isinstance(answer, list) else [answer]


def navigate(
    context: CheckoutContext,
    position: dict,
    relation: str,
    limits: dict | None = None,
    *,
    request: _Request,
    allow: Callable[[Path], bool] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> dict[str, Any]:
    """Traverse one relation breadth first. The cursor is zero-based UTF-16."""
    limits = limits or {}
    depth = limits.get("depth", 1)
    count = limits.get("results", 50)
    if (
        type(depth) is not int
        or type(count) is not int
        or not (1 <= depth <= 8 and 1 <= count <= 200)
    ):
        raise ValueError("Expected depth 1–8 and results 1–200")
    root = context.root / context.source_path

    def check(uri: str) -> None:
        file = workspace_path(root, uri)
        if allow and not allow(file):
            raise ValueError("File outside collection policy")

    check(position["uri"])
    _key(position)
    edges: list[dict] = []

    def finish(reason: str) -> dict:
        return {
            "edges": edges,
            "continuation": reason,
            "generation": context.generation,
            "head": context.head,
        }

    if relation not in _RELATIONS:
        return finish("unsupported")
    if relation == "import" and not _import_origin(
        workspace_path(root, position["uri"]), position
    ):
        return finish("unsupported")
    pending = deque([(position, 1)])
    visited = set()
    status = "complete"
    while pending:
        point, level = pending.popleft()
        key = (point["uri"], *_key(point))
        if key in visited:
            continue
        visited.add(key)
        if cancelled():
            return finish("cancelled")
        if level > depth:
            status = "depth_limit"
            continue
        for item in _neighbors(request, point, relation, check):
            if cancelled():
                return finish("cancelled")
            if len(edges) >= count:
                return finish("result_limit")
            target = item.get("location", item)
            uri = target.get("targetUri") or target.get("uri") or point["uri"]
            check(uri)
            if relation == "import" and uri == point["uri"]:
                continue
            bounds = (
                target.get("targetSelectionRange")
                or target.get("selectionRange")
                or target["range"]
            )
            if _key(bounds["start"]) > _key(bounds["end"]):
                raise ValueError("Invalid target range")
            edge = NavigationEdge(
                relation,
                point,
                {"uri": uri, "range": bounds},
                item.get("name", ""),
                "semantic",
                context.generation,
                context.head,
            )
            edges.append(asdict(edge))
            if relation in {"incomingCalls", "outgoingCalls"}:
                pending.append(({"uri": uri, **bounds["start"]}, level + 1))
    return finish(status)
