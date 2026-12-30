"""The bounded neighbourhood of one node, in both directions.

Contracts: docs/spec/features/knowledge-graph/design.md (``indexed.links/1``).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from indexed.core.link_scope import (
    LinkScope,
    Resolved,
    gap,
    open_link_stores,
    parse_node_input,
)
from indexed.protocols.links import parse_node_id
from indexed.protocols.graph import GraphFilters
from indexed.core.graph_filters import GraphView, wanted_relations

MAX_DEPTH = 3

#: Which edges get the node limit first: a PR's files must not crowd out its issue.
_PRIORITY = (
    "closes",
    "merged_as",
    "mentions",
    "contains_commit",
    "changes_path",
    "imports",
    "links",
    "references",
)
#: The PR list that, when cut, can hide a link into a node of this kind.
_HIDDEN_BY = {
    "commit": "commits",
    "file": "files",
    "item": "closingIssuesReferences",
}


def query_links(
    node: str | None,
    names: Sequence[str],
    collections_path: str,
    workspace: Path | None,
    *,
    depth: int | None = None,
    relations: Sequence[str] | None = None,
    direction: str | None = None,
    filters: GraphFilters | None = None,
    limit: int | None = None,
    collection: str | None = None,
    file: str | None = None,
    overview: bool = False,
) -> dict[str, Any]:
    """Resolve one seed or explicitly request a bounded collection overview."""
    budget = 100 if limit is None else limit
    if overview:
        if any(
            value is not None for value in (node, collection, file, depth, direction)
        ):
            raise ValueError("Overview cannot take a seed, depth or direction")
    elif not (
        (node is not None and collection is None and file is None)
        or (node is None and collection and file)
    ):
        raise ValueError("Supply either a node or both collection and file")
    with open_link_stores(names, collections_path, workspace) as scope:
        if overview:
            return scope.overview(limit=budget, relations=relations, filters=filters)
        node_id = (
            parse_node_input(node)
            if node is not None
            else scope.file_seed(collection or "", file or "")
        )
        return neighbourhood(
            node_id,
            scope=scope,
            depth=1 if depth is None else depth,
            relations=set(relations or ()),
            limit=budget,
            direction="both" if direction is None else direction,
            filters=filters,
        )


def neighbourhood(
    node_id: str,
    *,
    scope: LinkScope,
    depth: int = 1,
    relations: set[str] | None = None,
    limit: int = 100,
    direction: str = "both",
    filters: GraphFilters | None = None,
) -> dict[str, Any]:
    """Return indexed.links/1 with an authorized center, even if it is isolated."""
    if not 1 <= depth <= MAX_DEPTH:
        raise ValueError(f"depth must be 1 to {MAX_DEPTH}, got {depth}")
    if not 1 <= limit <= 100:
        raise ValueError("Walk limit must be 1 to 100")
    if direction not in ("both", "in", "out"):
        raise ValueError("Direction must be in, out or both")
    wanted = wanted_relations(relations)
    view = GraphView(scope, filters)
    start, candidates = _start(scope, node_id)
    view.seed = start.id
    view.entry(start)
    known: dict[str, Resolved] = {}

    def canonical(end: str) -> Resolved:
        if end in start.keys:
            return start
        if end not in known:
            known[end] = scope.resolve(end)
        return known[end]

    def incident(found: Resolved):
        for incoming in (False, True):
            if direction != "both" and incoming != (direction == "in"):
                continue
            for edge in scope.edges(found.keys, wanted, incoming=incoming, view=view):
                source, target = canonical(edge["source"]), canonical(edge["target"])
                triple = source.id, edge["relation"], target.id
                other = source if incoming else target
                if other.id == start.id or view.accepts(other):
                    yield triple, other, edge["proofs"]

    seen = {start.id: start}
    edges: dict[tuple[str, str, str], list[dict]] = {}
    frontier, full = [start], False
    for _ in range(depth):
        reached: list[Resolved] = []
        level = [row for found in frontier for row in incident(found)]
        level.sort(key=lambda row: _PRIORITY.index(row[0][1]))
        for triple, other, proofs in level:
            if other.id not in seen:
                if len(seen) >= limit:
                    full = True
                    continue
                seen[other.id] = other
                # An unclear node must not join unrelated documents.
                if other.status == "resolved":
                    reached.append(other)
            kept = edges.setdefault(triple, [])
            kept += [proof for proof in proofs if proof not in kept]
        frontier = reached
    deeper = any(t not in edges for found in frontier for t, _, _ in incident(found))

    gaps = scope.problem_gaps(view) + _node_gaps(scope, start, candidates, seen, view)
    gaps.extend(scope.cut_gaps(seen, view))
    if direction != "in":
        gaps.extend(scope.file_gaps(seen, wanted, view))
    if full:
        detail = f"stopped at {limit} nodes; narrow with --relation (MCP `relations`)"
        gaps.append(gap(start.id, "truncated", detail))
    return {
        "schema": "indexed.links/1",
        "center": start.id,
        "nodes": {key: view.entry(found) for key, found in seen.items()},
        "truncated": full or deeper,
        "edges": [
            {"from": source, "relation": relation, "to": target, "proofs": proofs}
            for (source, relation, target), proofs in edges.items()
        ],
        "gaps": gaps,
    }


def _start(scope: LinkScope, node_id: str) -> tuple[Resolved, list[str]]:
    """Resolve the start node and name what an unclear one could mean."""
    found = scope.resolve(node_id)
    key = parse_node_id(found.id)
    if found.status == "resolved" or key.kind != "ticket" or key.namespace:
        return found, []
    # A key without a tracker host also matches links that name one.
    hosts = sorted(
        {name for store in scope.stores.values() for name in store.spellings(key.id)}
        - {found.id}
    )
    if len(hosts) > 1:
        return Resolved(found.id, "ambiguous", found.keys), hosts
    return Resolved(found.id, found.status, found.keys | set(hosts)), []


def _node_gaps(
    scope: LinkScope,
    start: Resolved,
    candidates: list[str],
    seen: dict[str, Resolved],
    view: GraphView,
) -> list[dict[str, Any]]:
    gaps = []
    if start.status == "unresolved":
        detail = "not indexed in the collections in scope"
        if parse_node_id(start.id).kind == "commit":
            detail = "a commit is not an indexed document; a pull request names it"
        gaps.append(gap(start.id, "unresolved_target", detail))
    for found in seen.values():
        if found.status == "ambiguous":
            detail = "several documents answer to this reference"
            if found is start and candidates:
                detail = f"{detail}: {', '.join(candidates)}"
            gaps.append(gap(found.id, "ambiguous_target", detail))
    name = _HIDDEN_BY.get(parse_node_id(start.id).kind)
    if name and (cut := scope.cut(name, view)):
        detail = f"cut {name} lists: {', '.join(cut)}"
        gaps.append(gap(start.id, "truncated", detail))
    return gaps


__all__ = ["MAX_DEPTH", "neighbourhood", "query_links"]
