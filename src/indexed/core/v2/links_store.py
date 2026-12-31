"""Per-collection link graph over LlamaIndex ``SimplePropertyGraphStore``.

Every write rebuilds a new store from the kept proofs: LlamaIndex's deletes drop
shared nodes or leave dangling triplets. Contracts: features/knowledge-graph/design.md.
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from collections.abc import Iterable
from itertools import chain
from pathlib import Path
from typing import Any

from loguru import logger

from indexed.core.v2.file_resolution import (
    FILE_RELATIONS,
    check_file_facts,
    declared_roots,
    resolve_files,
)

_GRAPH_FILE = "property_graph_store.json"
_META_FILE = "links_meta.json"
_SCHEMA = 1
_FILE_EXTRACTOR = 3
#: Parsed graphs kept by long-lived servers; one entry per storage directory.
_CACHE_SIZE = 16

Edge = dict[str, Any]
_Triple = tuple[str, str, str]
_Nodes = dict[str, dict[str, Any]]
_Proofs = dict[_Triple, list[dict[str, Any]]]


_Identity = tuple[tuple[int, int, int], ...]
_cache: OrderedDict[Path, tuple[_Identity, LinksStore]] = OrderedDict()
_cache_lock = threading.Lock()


class LinksStore:
    """Read-only adjacency view of one collection's persisted graph."""

    def __init__(self, nodes: _Nodes, proofs: _Proofs, *, complete: bool) -> None:
        self._nodes = nodes
        self._proofs = proofs
        self._complete = complete
        self._files: _Nodes = {}
        self._aliases: dict[str, set[str]] = {}
        for node_id, properties in nodes.items():
            if node_id.startswith("file|local|") and (
                properties.get("pending") or properties.get("checkout_path")
            ):
                self._files[node_id] = properties
            for alias in properties.get("aliases", []):
                self._aliases.setdefault(alias, set()).add(node_id)
        self._out: dict[str, list[_Triple]] = {}
        self._into: dict[str, list[_Triple]] = {}
        for triple in sorted(proofs):
            self._out.setdefault(triple[0], []).append(triple)
            self._into.setdefault(triple[2], []).append(triple)

        # A bare key may name several trackers. Index spellings once, including
        # unindexed endpoints for walks, without making those endpoints owners.
        self._tickets: dict[str, set[str]] = {}
        for name in chain(nodes, self._aliases, self._out, self._into):
            if name.startswith("ticket|"):
                self._tickets.setdefault(name.rsplit("|", 1)[-1], set()).add(name)

    @classmethod
    def open(cls, storage: Path) -> LinksStore | None:
        """Load ``storage``; ``None`` when links were never written there."""
        if not (storage / _META_FILE).is_file():
            return None
        identity = _identity(storage)
        with _cache_lock:
            cached = _cache.get(storage)
            if cached is not None and cached[0] == identity:
                _cache.move_to_end(storage)
                return cached[1]
        graph = _read_graph(storage)
        if graph is None:
            return cls({}, {}, complete=False)  # not cached: it may be transient
        nodes, proofs, complete = graph
        store = cls(nodes, proofs, complete=complete)
        # A file replaced while it was read must be read again next time.
        if identity is not None and identity == _identity(storage):
            with _cache_lock:
                _cache[storage] = identity, store
                _cache.move_to_end(storage)
                while len(_cache) > _CACHE_SIZE:
                    _cache.popitem(last=False)
        return store

    @property
    def complete(self) -> bool:
        return self._complete

    def document_ids(self) -> tuple[str, ...]:
        """Indexed documents, including those with no recorded links."""
        return tuple(sorted(self._nodes))

    def file_facts(self) -> Iterable[tuple[str, dict[str, Any]]]:
        """Only files with unresolved evidence or a managed checkout alias."""
        return self._files.items()

    def module_ids(self) -> Iterable[str]:
        return (key for key in self._into if key.startswith("module|"))

    def importers(self, module: str) -> Iterable[str]:
        return (
            source
            for source, relation, _ in self._into.get(module, ())
            if relation == "imports"
        )

    def source_ids(self) -> tuple[str, ...]:
        """Sources of recorded edges, including non-document endpoints."""
        return tuple(self._out)

    def node(self, node_id: str) -> dict[str, Any] | None:
        """The indexed node known by this id or alias; ``None`` if absent or unclear."""
        found = self._resolve(node_id)
        if found is None:
            return None
        return {"id": found, **self._nodes[found]}

    def claimants(self, node_id: str) -> set[str]:
        """Indexed node ids answering to ``node_id``; more than one is ambiguous."""
        if node_id.startswith("ticket||"):
            # A ticket without a tracker host matches its key on any tracker.
            key = node_id.removeprefix("ticket||")
            names = self._tickets.get(key, set())
        else:
            names = {node_id}
        found: set[str] = set()
        for name in names:
            if name in self._nodes:
                found.add(name)
            else:
                found |= self._aliases.get(name, set())
        return found

    def spellings(self, key: str) -> set[str]:
        """Every ``ticket|host|key`` named here, indexed or only referenced."""
        return set(self._tickets.get(key, ()))

    def cut(self, name: str) -> set[str]:
        """Indexed node ids whose ``name`` list the source cut short."""
        return {i for i, p in self._nodes.items() if name in p.get("truncated", [])}

    def aliases(self, node_id: str) -> set[str]:
        """Every key of the node behind ``node_id``, the given one included."""
        found = self._resolve(node_id)
        if found is None:
            return {node_id}
        return {node_id, found, *self._nodes[found].get("aliases", [])}

    def out(self, node_id: str, relations: set[str] | None = None) -> list[Edge]:
        return self._edges(self._out.get(node_id, []), relations)

    def into(self, node_id: str, relations: set[str] | None = None) -> list[Edge]:
        return self._edges(self._into.get(node_id, []), relations)

    def _resolve(self, node_id: str) -> str | None:
        if node_id in self._nodes:
            return node_id
        claimers = self._aliases.get(node_id, set())
        # A key two nodes answer to must not pick one of them.
        return next(iter(claimers)) if len(claimers) == 1 else None

    def _edges(
        self, triples: Iterable[_Triple], relations: set[str] | None
    ) -> list[Edge]:
        return [
            {
                "source": source,
                "relation": relation,
                "target": target,
                "proofs": list(self._proofs[source, relation, target]),
            }
            for source, relation, target in triples
            if relations is None or relation in relations
        ]


def _read_graph(storage: Path) -> tuple[_Nodes, _Proofs, bool] | None:
    """``storage``'s nodes, proofs and completeness; ``None`` when damaged."""
    from indexed.utils.links import EXTRACTOR_VERSION

    try:
        meta = json.loads((storage / _META_FILE).read_text(encoding="utf-8"))
        if meta["schema"] != _SCHEMA:
            raise ValueError(f"unknown links schema {meta['schema']!r}")
        complete = meta["complete"] is True
        complete = complete and meta["extractor"] == EXTRACTOR_VERSION
        nodes, proofs = _load(storage / _GRAPH_FILE)
        if any(i.startswith("file|local|") for i in nodes):
            complete = complete and meta.get("file_extractor") == _FILE_EXTRACTOR
        return nodes, proofs, complete
    except Exception as error:  # any damage means "no links", never a crash
        logger.warning(f"Unreadable link graph in {storage}: {error!r}")
        return None


def _identity(storage: Path) -> _Identity | None:
    try:
        stats = [(storage / name).stat() for name in (_GRAPH_FILE, _META_FILE)]
    except OSError:
        return None
    return tuple((s.st_ino, s.st_mtime_ns, s.st_size) for s in stats)


def write_links(
    storage: Path,
    previous: Path | None,
    documents: list[dict],
    deletions: list[str],
    *,
    created: bool,
    reader: dict[str, Any] | None = None,
    directory: Path | None = None,
) -> None:
    """Write ``previous``'s graph, updated by ``documents``, into ``storage``.

    Call after ``persist``. ``documents`` replace their earlier contribution,
    ``deletions`` lose theirs, all other documents keep theirs.
    """
    from indexed.utils.links import EXTRACTOR_VERSION

    old = None  # read bare: a write needs no adjacency maps and no cache entry
    if previous is not None and (previous / _META_FILE).is_file():
        old = _read_graph(previous) or ({}, {}, False)
    complete = created or (old is not None and old[2])
    complete = complete and all(d.get("links") is not None for d in documents)

    dropped = {_clean(i) for i in (*deletions, *(d["id"] for d in documents))}
    nodes: _Nodes = {}
    proofs: dict[_Triple, dict[str, dict[str, Any]]] = {}

    def add(triple: _Triple, proof: dict[str, Any]) -> None:
        # Keyed by content, so a source that states a proof twice stores it once.
        proofs.setdefault(triple, {})[json.dumps(proof, sort_keys=True)] = proof

    if old is not None:
        nodes = {i: p for i, p in old[0].items() if p["doc"] not in dropped}
        for triple, kept in old[1].items():
            if triple[1] in FILE_RELATIONS:
                continue
            for proof in kept:
                if proof["doc"] not in dropped:
                    add(triple, proof)

    for document in documents:
        links = _clean(document.get("links"))
        if links is None:
            continue
        node, doc_id = links["node"], _clean(document["id"])
        nodes[node["id"]] = {
            "doc": doc_id,
            **{k: node.get(k) for k in ("title", "state", "url", "updated_at")},
            "aliases": sorted(set(links["keys"])),
            "truncated": links["truncated"],
        }
        if node["id"].startswith("file|local|"):
            nodes[node["id"]]["declarations"] = links.get("declarations", [])
        for ref in links["refs"]:
            add(
                (ref["source"], ref["relation"], ref["target"]),
                {**ref["proof"], "doc": doc_id},
            )

    references, roots = resolve_files(nodes, directory or storage.parent, reader or {})
    for source, relation, target, proof in references:
        add((source, relation, target), {**proof, "doc": nodes[source]["doc"]})

    _save(storage, nodes, {t: [p[k] for k in sorted(p)] for t, p in proofs.items()})
    meta = {"schema": _SCHEMA, "extractor": EXTRACTOR_VERSION, "complete": complete}
    if any(i.startswith("file|local|") for i in nodes):
        meta["file_extractor"] = _FILE_EXTRACTOR
        meta["source_roots"] = roots
    (storage / _META_FILE).write_text(json.dumps(meta), encoding="utf-8")


def roots_changed(storage: Path, reader: dict[str, Any]) -> bool:
    """An excluded pyproject.toml or go.mod can change import resolution on an otherwise empty update."""
    if reader.get("type") != "localFiles" or not reader.get("basePath"):
        return False
    try:
        meta = json.loads((storage / _META_FILE).read_bytes())
        return "source_roots" in meta and meta["source_roots"] != list(
            declared_roots(Path(reader["basePath"]).resolve())
        )
    except OSError, TypeError, ValueError:
        return False


def links_changed(
    storage: Path, documents: list[dict], *, reader: dict[str, Any] | None = None
) -> bool:
    """Whether :func:`write_links` with ``documents`` would change ``storage``."""
    import tempfile

    if reader and roots_changed(storage, reader):
        return True
    stored = (storage / _META_FILE).is_file()
    if not stored and all(d.get("links") is None for d in documents):
        return False
    with tempfile.TemporaryDirectory() as scratch:
        write_links(
            Path(scratch),
            storage,
            documents,
            [],
            created=False,
            reader=reader,
            directory=storage.parent,
        )
        return not stored or _read_graph(Path(scratch)) != _read_graph(storage)


def _clean(value: Any) -> Any:
    """Escape lone surrogates, which the graph file cannot encode."""
    if isinstance(value, str):
        return value.encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value


def _save(storage: Path, nodes: _Nodes, proofs: _Proofs) -> None:
    from llama_index.core.graph_stores.simple_labelled import SimplePropertyGraphStore
    from llama_index.core.graph_stores.types import EntityNode, Relation

    store = SimplePropertyGraphStore()
    store.upsert_nodes([EntityNode(name=i, properties=p) for i, p in nodes.items()])
    # Endpoints that are not indexed are created bare by LlamaIndex.
    store.upsert_relations(
        [
            Relation(
                source_id=source,
                label=relation,
                target_id=target,
                properties={"proofs": kept},
            )
            for (source, relation, target), kept in sorted(proofs.items())
        ]
    )
    storage.mkdir(parents=True, exist_ok=True)
    store.persist(str(storage / _GRAPH_FILE))


def _load(path: Path) -> tuple[_Nodes, _Proofs]:
    from llama_index.core.graph_stores.simple_labelled import SimplePropertyGraphStore

    graph = SimplePropertyGraphStore.from_persist_path(str(path)).graph
    nodes = {i: n.properties for i, n in graph.nodes.items() if "doc" in n.properties}
    proofs = {
        (source.id, relation.label, target.id): relation.properties["proofs"]
        for source, relation, target in graph.get_triplets()
    }
    _check_shape(nodes, proofs)
    return nodes, proofs


def _check_shape(nodes: _Nodes, proofs: _Proofs) -> None:
    """Reject what LlamaIndex loads but a walk or a rewrite would choke on."""
    for node_id, properties in nodes.items():
        if node_id.startswith("file|local|"):
            check_file_facts(properties)
        aliases = properties.get("aliases")
        if not (
            isinstance(properties["doc"], str)
            and isinstance(properties.get("truncated"), list)
            and isinstance(aliases, list)
            and all(isinstance(alias, str) for alias in aliases)
        ):
            raise ValueError("malformed link node")
    for stated in proofs.values():
        if not isinstance(stated, list) or not all(
            isinstance(proof, dict) and isinstance(proof.get("doc"), str)
            for proof in stated
        ):
            raise ValueError("malformed link proofs")


__all__ = ["Edge", "LinksStore", "links_changed", "roots_changed", "write_links"]
