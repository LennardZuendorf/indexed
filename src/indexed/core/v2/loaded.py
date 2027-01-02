"""Process-lifetime cache of what a v2 search reads from disk.

A long-lived MCP server used to re-parse every collection's vectors and rebuild
the ONNX session on every query. Both are pure functions of files on disk, so
they are kept here: collections keyed by path and validated against the files'
stat stamps on every lookup, embed models keyed by name.

Everything handed out is shared between searches and must not be mutated.
LlamaIndex/numpy imports stay function-local (CLI startup <1s).
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional, Tuple

from indexed.utils.publish_lock import reading

if TYPE_CHECKING:
    import numpy as np
    from llama_index.core.base.embeddings.base import BaseEmbedding

    from indexed.core.v2.config_models import CoreV2EmbeddingConfig
    from indexed.core.v2.lexical import LexicalShard
    from indexed.core.v2.manifest import V2Manifest

#: Chunks kept across all cached collections, least-recently-searched out first.
#: Bounded by chunks, not collections, because chunks are what cost memory.
_MAX_CACHED_CHUNKS = 50_000

#: How far a search scope may hold the cache past ``_MAX_CACHED_CHUNKS``. One search
#: walks its whole scope, so that scope is the working set a repeat query needs; a
#: bound that is a few chunks short of it does not degrade the cache, it empties it —
#: strict LRU over a cyclic access pattern is worst-case: every lookup misses, and
#: every query re-reads the corpus (~10 s for 51,679 chunks). Retention is therefore a
#: working set up to twice the bound, and never an exemption above that.
_RETAINED_CEILING_FACTOR = 2


def _retained_ceiling() -> int:
    """Chunks the scope of the current (or last) search may keep resident."""
    return _RETAINED_CEILING_FACTOR * _MAX_CACHED_CHUNKS


#: Embed models kept; a scope rarely mixes more than its old and new model.
_MAX_CACHED_MODELS = 2

_Stamp = Tuple[Tuple[int, int, int], ...]


@dataclass
class LoadedCollection:
    """One collection's searchable state: chunks, vectors and lexical stats."""

    manifest: "V2Manifest"
    docs: Dict[str, Any]
    node_ids: List[str]
    vectors: "np.ndarray"
    norms: "np.ndarray"
    #: Set when the vectors live in an external store instead of ``vectors``.
    store_dir: Optional[Path] = None

    @cached_property
    def lexical(self) -> "LexicalShard":
        """BM25 statistics, built on the first hybrid search only."""
        from indexed.core.v2.lexical import LexicalShard

        return LexicalShard(
            {node_id: node.get_content() for node_id, node in self.docs.items()}
        )

    def nearest(self, query_vector: List[float], limit: int) -> List[Tuple[str, float]]:
        """The ``limit`` chunks most cosine-similar to the query, ties by node id."""
        import numpy as np

        if not self.node_ids:
            return []
        if self.store_dir is not None:
            from indexed.core.v2.backends import search

            return search(
                self.manifest, self.store_dir, query_vector, self.node_ids, limit
            )
        query = np.asarray(query_vector, dtype=np.float64)
        # einsum, not BLAS: identical rows must score identically wherever they
        # sit, or duplicate chunks would order by floating-point noise.
        products = np.einsum("ij,j->i", self.vectors, query, dtype=np.float64)
        scale = self.norms * np.linalg.norm(query)
        scores = np.divide(
            products, scale, out=np.zeros_like(products), where=scale > 0
        )
        ranked = sorted(
            zip(self.node_ids, scores.tolist()), key=lambda item: (-item[1], item[0])
        )
        return ranked[:limit]


_lock = threading.Lock()
_collections: "OrderedDict[str, Tuple[_Stamp, LoadedCollection]]" = OrderedDict()
_models: "OrderedDict[Tuple[Callable[..., Any], str], BaseEmbedding]" = OrderedDict()
_retained: "frozenset[str]" = frozenset()


def retain(collection_dirs: Iterable[Path]) -> None:
    """Make ``collection_dirs`` the scope eviction protects.

    Called by the search facade with the collections one query walks, before it walks
    them: that scope is the working set the next query asks for, and evicting a
    collection the query in flight has yet to read is what turns a bound the scope
    misses by a few chunks into a full reload per query.
    """
    global _retained
    retained = frozenset(str(Path(path).absolute()) for path in collection_dirs)
    with _lock:
        _retained = retained


def _trim_locked() -> None:
    """Evict least-recently-searched entries until the cache is within its bounds.

    Everything outside the retained scope goes first, and only up to the plain bound.
    Above that only a retained scope may hold the cache, and it is held to the
    ceiling — the memory bound outranks a scope that cannot fit even so.
    """
    held = sum(len(entry.docs) for _, entry in _collections.values())
    for key in [key for key in _collections if key not in _retained]:
        if held <= _MAX_CACHED_CHUNKS:
            return
        held -= len(_collections.pop(key)[1].docs)
    ceiling = _retained_ceiling()
    while held > ceiling and _collections:
        _, (_, evicted) = _collections.popitem(last=False)
        held -= len(evicted.docs)


def _stamp(collection_dir: Path) -> Optional[_Stamp]:
    """Identity of the files a load reads, or ``None`` when one is missing."""
    storage = collection_dir / "storage"
    try:
        stats = [
            path.stat()
            for path in (
                collection_dir / "manifest.json",
                storage / "docstore.json",
                storage / "default__vector_store.json",
            )
        ]
    except OSError:
        return None
    # The inode catches an atomic swap that lands within one mtime tick.
    return tuple((stat.st_ino, stat.st_mtime_ns, stat.st_size) for stat in stats)


def _read_collection(collection_dir: Path) -> LoadedCollection:
    from indexed.core.v2.manifest import V2Manifest
    from indexed.core.v2.stores import load_search_data

    raw = json.loads((collection_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest = V2Manifest.from_disk(raw)
    docs, node_ids, vectors = load_search_data(collection_dir / "storage", manifest)

    import numpy as np

    norms = np.linalg.norm(vectors.astype(np.float64), axis=1)
    store_dir = (
        None if manifest.engine.vector_store == "simple" else collection_dir / "storage"
    )
    return LoadedCollection(manifest, docs, node_ids, vectors, norms, store_dir)


def load_collection(collection_dir: Path) -> LoadedCollection:
    """The collection at ``collection_dir``, reloaded only when its files changed."""
    with reading(collection_dir):
        return _load_unswapped(collection_dir)


def _load_unswapped(collection_dir: Path) -> LoadedCollection:
    key = str(collection_dir.absolute())
    stamp = _stamp(collection_dir)
    with _lock:
        cached = _collections.get(key)
        if cached is not None and cached[0] == stamp:
            _collections.move_to_end(key)
            return cached[1]

    loaded = _read_collection(collection_dir)
    # Cache only what was read from one unchanging version of the files.
    if stamp is not None and stamp == _stamp(collection_dir):
        with _lock:
            _collections.pop(key, None)
            # Inserting one that can never fit would evict all the others first.
            if len(loaded.docs) <= _MAX_CACHED_CHUNKS:
                _collections[key] = (stamp, loaded)
            _trim_locked()
    return loaded


def load_embed_model(
    model_name: str, config: "CoreV2EmbeddingConfig | None" = None
) -> "BaseEmbedding":
    """The query embedder for ``model_name``, built once per process."""
    from indexed.core.v2.config_models import CoreV2EmbeddingConfig
    from indexed.core.v2.egress import endpoint
    from indexed.core.v2.embedding.local import build_embed_model

    # Keyed by the builder too, so a substituted factory never sees a stale model.
    if config is None:
        config = CoreV2EmbeddingConfig(model_name=model_name)
    key = (build_embed_model, f"{config.provider}\0{endpoint(config)}\0{model_name}")
    with _lock:
        if key in _models:
            _models.move_to_end(key)
            return _models[key]
    model = build_embed_model(config)
    with _lock:
        _models[key] = model
        while len(_models) > _MAX_CACHED_MODELS:
            _models.popitem(last=False)
    return model


__all__ = ["LoadedCollection", "load_collection", "load_embed_model"]
