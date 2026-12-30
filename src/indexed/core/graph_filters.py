"""Filter scoped document memberships before traversing or budgeting the graph."""

from __future__ import annotations

import re
from collections.abc import Sequence
from time import monotonic
from typing import TYPE_CHECKING, Any, get_args

from indexed.protocols.graph import GraphFilters
from indexed.protocols.links import Kind, Relation

if TYPE_CHECKING:
    from indexed.core.link_scope import LinkScope, Resolved

_TYPES = {"localfiles": "files", "jiracloud": "jira", "confluencecloud": "confluence"}
_ALL = frozenset(get_args(Relation))


def wanted_relations(values: Sequence[str] | set[str] | None) -> set[str]:
    if unknown := set(values or ()) - _ALL:
        raise ValueError(
            f"Unknown relation {', '.join(sorted(unknown))}; use {', '.join(sorted(_ALL))}."
        )
    return set(values or _ALL)


def _source(value: str) -> str:
    return _TYPES.get(value.lower(), value.lower())


def _group(kind: str, path: str) -> str:
    if kind != "file" or not path:
        return kind
    parts = path.split("/")
    if len(parts) < 2:
        return "Root"
    if parts[0] == "src" and len(parts) > 3:
        return parts[2]
    if parts[0] == "docs":
        return "docs/" + parts[1] if len(parts) > 2 else "Docs"
    return parts[0]


def relative_path(path: str) -> str:
    path = path.strip().replace("\\", "/").removeprefix("./").rstrip("/")
    if (
        not path
        or re.match(r"^[A-Za-z]:", path)
        or any(p in {"", ".", ".."} for p in path.split("/"))
    ):
        raise ValueError("Expected a collection-relative path")
    return path


def _within(path: str, prefixes: list[str]) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


def _compile(pattern: str):
    # Limit syntax to the subset shared with the offline worker. No group
    # extensions, counted repetitions, flags, backreferences or nested repeats.
    import regex

    if len(pattern) > 256 or re.search(r"[(){}]|\\[a-zA-Z0-9]|[?*+]{2}", pattern):
        raise ValueError(
            "Unsupported path regex (max 256 characters, no groups or nested repeats)"
        )
    try:
        return regex.compile(pattern)
    except regex.error as exc:
        raise ValueError(f"Invalid path regex: {exc}") from exc


class GraphView:
    """One query's canonical entries, each with a path per contributing store."""

    def __init__(self, scope: LinkScope, filters: GraphFilters | None):
        self.scope = scope
        f = self.filters = filters or GraphFilters()
        if invalid := set(f.kinds or ()) - set(get_args(Kind)):
            raise ValueError("Unknown node kind: " + ", ".join(sorted(invalid)))
        self.types = {_source(t) for t in f.source_types or ()}
        self.include = [relative_path(p) for p in f.include or ()]
        self.exclude = [relative_path(p) for p in f.exclude or ()]
        self.pattern = _compile(f.path_regex) if f.path_regex else None
        self.remaining = 2.0
        self._accepted: dict[str, bool] = {}
        self._entries: dict[str, dict[str, Any]] = {}

    def entry(self, found: Resolved) -> dict[str, Any]:
        if found.id not in self._entries:
            node = self.scope.entry(found)
            rows = []
            if found.node:
                for name, store in self.scope.stores.items():
                    doc = store.node(found.id)
                    if doc is None or doc["id"] != found.id:
                        continue
                    path = ""
                    if node["kind"] == "file":
                        path = (doc.get("path") or doc.get("title") or "").replace(
                            "\\", "/"
                        )
                    rows.append(
                        {
                            "collection": name,
                            "type": self.scope.readers.get(name, {}).get("type", ""),
                            "path": path,
                            "group": _group(node["kind"], path),
                        }
                    )
            if rows:
                node["memberships"] = rows
                node["collections"] = {row["collection"]: row["type"] for row in rows}
            self._entries[found.id] = node
        return self._entries[found.id]

    def _search(self, path: str) -> bool:
        if self.pattern is None:
            return True
        if not path:
            return False
        start = monotonic()
        try:
            if self.remaining <= 0:
                raise TimeoutError
            return self.pattern.search(path, timeout=self.remaining) is not None
        except TimeoutError as exc:
            raise ValueError("Path regex timed out") from exc
        finally:
            self.remaining -= monotonic() - start

    def accepts(self, found: Resolved) -> bool:
        if found.id not in self._accepted:
            self._accepted[found.id] = self._matches(self.entry(found))
        return self._accepted[found.id]

    def _matches(self, node: dict[str, Any]) -> bool:
        f = self.filters
        if f.kinds and node["kind"] not in f.kinds:
            return False
        rows: list[dict[str, Any]] = node.get("memberships") or [
            {"collection": None, "type": "", "path": "", "group": node["kind"]}
        ]
        if any(_within(r["path"], self.exclude) for r in rows):
            return False
        return any(
            (not f.collections or r["collection"] in f.collections)
            and (not self.types or _source(r["type"]) in self.types)
            and (not f.groups or r["group"] in f.groups)
            and (not self.include or _within(r["path"], self.include))
            and self._search(r["path"])
            for r in rows
        )
