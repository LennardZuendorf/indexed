"""Open the link graphs a request may read and resolve node ids across them.

Contracts: docs/spec/features/knowledge-graph/design.md.
"""

from __future__ import annotations

import json
from collections.abc import Generator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from indexed.config.checkout_generations import (
    CheckoutRepositoryError,
    lease_checkout,
)
from indexed.config.errors import ConfigurationError
from indexed.core.collection_guard import reading, validate_collection_name
from indexed.core.errors import CoreV2Error
from indexed.core.link_remedies import is_local_store, rebuild_advice, update_advice
from indexed.core.v2.links_store import Edge, LinksStore
from indexed.protocols.developer import CheckoutContext
from indexed.protocols.links import NodeKey, format_node_id, parse_node_id

#: What a damaged or unreachable collection raises while it is opened.
UNREADABLE = (
    ConfigurationError,
    CoreV2Error,
    OSError,
    ValueError,
    KeyError,  # bindings.json of the wrong shape
    TypeError,
    AttributeError,
)
_PROOF_FIELDS = ("kind", "field", "locator", "quote", "truncated")


def gap(
    at: str | None, code: str, detail: str, collection: str | None = None
) -> dict[str, Any]:
    """One entry of a payload's ``gaps``."""
    return {"at": at, "code": code, "detail": detail, "collection": collection}


@dataclass(frozen=True)
class Resolved:
    """What a node id stands for in this scope."""

    id: str
    status: str  # resolved | unresolved | ambiguous
    keys: frozenset[str]  # every id to query edges with
    node: dict[str, Any] | None = None


@dataclass
class LinkScope:
    """The link graphs of one request's collections, and nothing outside them."""

    stores: dict[str, LinksStore]
    code: dict[str, tuple[Path, CheckoutContext]]
    problems: dict[str, str]  # collection -> gap code
    readers: dict[str, dict[str, Any]] = field(default_factory=dict)  # manifests
    local: bool = False  # whether commands need ``--local``
    _resolved: dict[str, Resolved] = field(default_factory=dict)

    def resolve(self, node_id: str) -> Resolved:
        """Resolve ``node_id`` once; the stores do not change within a scope."""
        if node_id not in self._resolved:
            self._resolved[node_id] = self._resolve(node_id)
        return self._resolved[node_id]

    def _resolve(self, node_id: str) -> Resolved:
        """Resolve ``node_id``; claimers are counted over all stores first."""
        claimers = self._claimants(node_id)
        if len(claimers) != 1:
            status = "ambiguous" if claimers else "unresolved"
            return Resolved(node_id, status, frozenset({node_id}))
        found = next(iter(claimers))
        rows = [row for s in self.stores.values() if (row := s.node(found))]
        node = dict(max(rows, key=lambda row: row.get("updated_at") or ""))
        node["truncated"] = sorted({t for row in rows for t in row["truncated"]})
        names = {a for s in self.stores.values() for a in s.aliases(found)}
        key = parse_node_id(found)
        if key.kind == "ticket":
            names.add(format_node_id("ticket", "", key.id))
        # A key that another node also claims must not pull in that node's links.
        keys = {a for a in names if self._claimants(a) <= {found}}
        return Resolved(found, "resolved", frozenset(keys | {node_id, found}), node)

    def edges(
        self,
        keys: frozenset[str],
        relations: set[str],
        *,
        incoming: bool = False,
    ) -> list[Edge]:
        """Edges leaving (or entering) any of ``keys``, merged over all stores."""
        merged: dict[tuple[str, str, str], dict[tuple, dict]] = {}
        for store in self.stores.values():
            query = store.into if incoming else store.out
            for key in sorted(keys):
                for edge in query(key, relations):
                    triple = edge["source"], edge["relation"], edge["target"]
                    proofs = merged.setdefault(triple, {})
                    for proof in edge["proofs"]:
                        row = {name: proof.get(name) for name in _PROOF_FIELDS}
                        proofs[tuple(row.values())] = row
        return [
            {
                "source": source,
                "relation": relation,
                "target": target,
                "proofs": list(proofs.values()),
            }
            for (source, relation, target), proofs in sorted(merged.items())
        ]

    def cut(self, name: str) -> list[str]:
        """Node ids in scope whose ``name`` list was cut short."""
        return sorted({i for store in self.stores.values() for i in store.cut(name)})

    def entry(self, found: Resolved) -> dict[str, Any]:
        """The payload ``nodes`` entry for a resolved, unclear or unindexed id."""
        key = parse_node_id(found.id)
        node = found.node or {}
        return {
            "id": found.id,
            "kind": key.kind,
            "title": node.get("title"),
            # An unindexed web link is its own address; nothing else is guessed.
            "url": node.get("url") or (key.id if key.kind == "url" else None),
            "state": node.get("state") or "unknown",
            "updated_at": node.get("updated_at"),
            "status": found.status,
        }

    def problem_gaps(self) -> list[dict[str, Any]]:
        """One gap per collection that could not be read in full."""
        gaps = []
        for name, code in self.problems.items():
            if code == "index_behind_checkout":
                detail = update_advice(name, local=self.local)
            elif code == "unavailable":
                detail = f"collection {name} cannot be read"
            else:
                state = "not built" if code == "links_not_built" else "incomplete"
                checkout = self.code.get(name)
                advice = rebuild_advice(
                    name,
                    self.readers.get(name, {}),
                    checkout=checkout[1] if checkout else None,
                    local=self.local,
                )
                detail = f"links of {name} are {state}; {advice}"
            gaps.append(gap(None, code, detail, name))
        return gaps

    def _claimants(self, node_id: str) -> set[str]:
        return {c for store in self.stores.values() for c in store.claimants(node_id)}


@contextmanager
def open_link_stores(
    names: Sequence[str], collections_path: str, workspace: Path | None
) -> Generator[LinkScope, None, None]:
    """Yield the scope of ``names``; managed generations stay leased inside."""
    scope = LinkScope({}, {}, {}, local=is_local_store(collections_path, workspace))
    with ExitStack() as stack:
        for name in dict.fromkeys(names):
            logical = Path(collections_path) / name
            try:
                validate_collection_name(name)
                with reading(logical):  # an index swap is waited out
                    if (
                        logical.is_symlink()
                        or not (logical / "manifest.json").is_file()
                    ):
                        raise ConfigurationError(f"No collection {name}")
                    reader = _reader(logical)
                directory, context = stack.enter_context(
                    lease_checkout(workspace, logical)
                )
            except CheckoutRepositoryError:
                continue  # another repository's code is healthy, just not ours
            except UNREADABLE as error:
                logger.warning(f"Links of collection {name!r} unreadable: {error!r}")
                stale = getattr(error, "stale_checkout", False)
                scope.problems[name] = (
                    "index_behind_checkout" if stale else "unavailable"
                )
                continue
            scope.readers[name] = reader
            if context is not None:
                scope.code[name] = directory, context
            with reading(directory):
                store = LinksStore.open(directory / "storage")
            if store is None:
                scope.problems[name] = "links_not_built"
                continue
            scope.stores[name] = store
            if not store.complete:
                scope.problems[name] = "links_incomplete"
        yield scope


def _reader(logical: Path) -> dict[str, Any]:
    """The manifest's ``reader``; a manifest that is not an object is unreadable."""
    manifest = json.loads((logical / "manifest.json").read_bytes())
    if not isinstance(manifest, dict):
        raise ValueError(f"manifest of {logical.name} is not an object")
    reader = manifest.get("reader")
    return reader if isinstance(reader, dict) else {}


def parse_node_input(text: str) -> str:
    """Return the node id for an id, GitHub URL, ``owner/repo#12`` or ticket key."""
    from indexed.utils.links import extract_references

    value = text.strip()
    if "|" in value:
        key = parse_node_id(value)
        return format_node_id(key.kind, key.namespace, key.id)
    if value and not any(char.isspace() for char in value):
        nobody = NodeKey("url", "", "")
        found = extract_references(
            value, source=nobody, field="", locator="", repo=None
        )
        if len(found) == 1:
            target = found[0].target
            return format_node_id(target.kind, target.namespace, target.id)
    raise ValueError(f"Not a node: {text!r}")


__all__ = [
    "LinkScope",
    "Resolved",
    "UNREADABLE",
    "gap",
    "open_link_stores",
    "parse_node_input",
]
