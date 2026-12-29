"""The bounded neighbourhood of one node, in both directions.

Contracts: docs/spec/features/knowledge-graph/design.md (``indexed.links/1``).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, get_args

from indexed.core.link_scope import (
    LinkScope,
    Resolved,
    gap,
    open_link_stores,
    parse_node_input,
)
from indexed.protocols.links import Relation, parse_node_id

MAX_DEPTH = 3
_RELATIONS = frozenset(get_args(Relation))
#: Which edges get the node limit first: a PR's files must not crowd out its issue.
_PRIORITY = ("closes", "merged_as", "mentions", "contains_commit", "changes_path")
#: The PR list that, when cut, can hide a link into a node of this kind.
_HIDDEN_BY = {
    "commit": "commits",
    "file": "files",
    "item": "closingIssuesReferences",
}


def query_links(
    node: str,
    names: Sequence[str],
    collections_path: str,
    workspace: Path | None,
    *,
    depth: int = 1,
    relations: Sequence[str] | None = None,
) -> dict[str, Any]:
    """``indexed.links/1`` for user input; the caller has resolved the scope."""
    node_id = parse_node_input(node)
    with open_link_stores(names, collections_path, workspace) as scope:
        return neighbourhood(
            node_id, scope=scope, depth=depth, relations=set(relations or ()) or None
        )


def neighbourhood(
    node_id: str,
    *,
    scope: LinkScope,
    depth: int = 1,
    relations: set[str] | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Return ``indexed.links/1``: at most ``limit`` nodes within ``depth`` hops."""
    if not 1 <= depth <= MAX_DEPTH:
        raise ValueError(f"depth must be 1 to {MAX_DEPTH}, got {depth}")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    if unknown := (relations or set()) - _RELATIONS:
        raise ValueError(
            f"Unknown relation {', '.join(sorted(unknown))}; "
            f"use {', '.join(sorted(_RELATIONS))}."
        )
    wanted = set(relations or _RELATIONS)
    start, candidates = _start(scope, node_id)
    known: dict[str, Resolved] = {}

    def canonical(end: str) -> Resolved:
        if end in start.keys:
            return start
        if end not in known:
            known[end] = scope.resolve(end)
        return known[end]

    def incident(found: Resolved):
        for incoming in (False, True):
            for edge in scope.edges(found.keys, wanted, incoming=incoming):
                source, target = canonical(edge["source"]), canonical(edge["target"])
                triple = source.id, edge["relation"], target.id
                yield triple, source if incoming else target, edge["proofs"]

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

    gaps = scope.problem_gaps() + _node_gaps(scope, start, candidates, seen)
    if full:
        detail = f"stopped at {limit} nodes; narrow with --relation (MCP `relations`)"
        gaps.append(gap(start.id, "truncated", detail))
    return {
        "schema": "indexed.links/1",
        "center": start.id,
        "nodes": {key: scope.entry(found) for key, found in seen.items()},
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
        if found.node and (cut := found.node["truncated"]):
            gaps.append(gap(found.id, "truncated", f"cut lists: {', '.join(cut)}"))
    name = _HIDDEN_BY.get(parse_node_id(start.id).kind)
    if name and (cut := scope.cut(name)):
        detail = f"cut {name} lists: {', '.join(cut)}"
        gaps.append(gap(start.id, "truncated", detail))
    return gaps


__all__ = ["MAX_DEPTH", "neighbourhood", "query_links"]
