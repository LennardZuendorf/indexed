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
    # Mirror regexPaths in viewer.js. Only atoms can take a quantifier.
    # Classes must be nonempty after an optional ^ and may also escape '-'.
    import regex

    atom = r"[^(){}\\\[\]|^$?*+]|\\[\\\[\].^$|?*+/]"
    char_class = r"\[(?!\^\])(?:[^\\\[\]]|\\[\\\[\].^$|?*+/-])+\]"
    grammar = rf"(?:[|^$]|(?:{atom}|{char_class})[?*+]?)*"
    if len(pattern) > 256 or not re.fullmatch(grammar, pattern):
        raise ValueError(
            "Unsupported path regex (max 256 characters, use literals, nonempty "
            "classes, anchors, alternation and single quantifiers)"
        )
    # Match the viewer's Unicode RegExp line boundaries, even in Unix filenames.
    # Consume escaped characters and entire classes before rewriting operators.
    operators = {".": r"[^\n\r\u2028\u2029]", "$": r"\Z"}
    pattern = re.sub(
        rf"{char_class}|\\.|[.$]",
        lambda m: operators.get(m[0], m[0]),
        pattern,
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

        self.seed: str | None = None
        self.cuts: dict[str, dict[str, list[str]]] = {}

    def selects(self, name: str, *, unknown_type: bool = False) -> bool:
        reader = self.scope.readers.get(name, {}).get("type", "")
        names = self.filters.collections
        return (not names or name in names) and (
            not self.types
            or (unknown_type and not reader)
            or _source(reader) in self.types
        )

    def entry(self, found: Resolved) -> dict[str, Any]:
        if found.id not in self._entries:
            self._entries[found.id] = self._select(found)
        return self._entries[found.id]

    def _select(self, found: Resolved) -> dict[str, Any]:
        node = self.scope.entry(found)
        kind = node["kind"]
        f = self.filters
        docs = {}
        rows = []
        excluded = False
        if found.node or kind == "module":
            for name, store in self.scope.stores.items():
                doc = store.node(found.id)
                if kind == "module" and any(
                    not self._excluded_importer(source)
                    for source in store.importers(found.id)
                ):
                    doc = dict[str, Any](id=found.id, truncated=[])
                if doc is None or doc["id"] != found.id:
                    continue
                path = ""
                if kind == "file":
                    path = (doc.get("path") or doc.get("title") or "").replace(
                        "\\", "/"
                    )
                # Exclusions apply even to memberships the positive filters discard.
                if _within(path, self.exclude):
                    excluded = True
                if not self.selects(name):
                    continue
                docs[name] = doc
                rows.append(
                    {
                        "collection": name,
                        "type": self.scope.readers.get(name, {}).get("type", ""),
                        "path": path,
                        "group": _group(kind, path),
                    }
                )
        matched = [r for r in rows if self._matches(r["group"], r["path"])]
        accepts = (
            bool(matched)
            if found.node or kind == "module"
            else (not f.collections and not self.types and self._matches(kind, ""))
        )
        self._accepted[found.id] = (
            accepts and not excluded and (not f.kinds or kind in f.kinds)
        )
        # The walk seed is allowed outside path and kind predicates.
        if not matched and found.id == self.seed:
            matched = rows
        if matched:
            selected = {r["collection"]: docs[r["collection"]] for r in matched}
            newest = max(selected.values(), key=lambda d: d.get("updated_at") or "")
            node = self.scope.entry(found, document=newest)
            node["memberships"] = matched
            node["collections"] = {r["collection"]: r["type"] for r in matched}
            for row in matched:
                name = row["collection"]
                doc = selected[name]
                if cut := doc["truncated"]:
                    self.cuts.setdefault(found.id, {})[name] = cut
                # A local viewer may narrow this snapshot to an older copy.
                if doc is not newest:
                    other = self.scope.entry(found, document=doc)
                    if changes := {k: v for k, v in other.items() if node[k] != v}:
                        row["overrides"] = changes
        elif found.node:
            node = self.scope.entry(found, document={})
        return node

    def _excluded_importer(self, source: str) -> bool:
        if not self.exclude:
            return False
        return any(
            _within(
                (doc.get("path") or doc.get("title") or "").replace("\\", "/"),
                self.exclude,
            )
            for store in self.scope.stores.values()
            if (doc := store.node(source))
        )

    def _matches(self, group: str, path: str) -> bool:
        return (
            (not self.filters.groups or group in self.filters.groups)
            and (not self.include or _within(path, self.include))
            and self._search(path)
        )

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
        self.entry(found)
        return self._accepted[found.id]
