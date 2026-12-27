"""SimpleVectorStore construction + manifest-dispatched LOAD (core-v2/2b).

Two entry points: :func:`new_storage_context` builds a fresh StorageContext
(SimpleVectorStore + default doc/index stores) for CREATE; :func:`load_storage_context`
loads a persisted one, dispatching on the manifest's recorded
``engine.vectorStore``. An unknown store id fails loud
(:class:`~indexed.core.errors.UnknownVectorStoreError`, R9) — the engine NEVER
silently substitutes ``simple`` for a store it can't load, so a collection built
for a future store is never mis-read.

Laziness: ``llama_index.core`` costs ~1.0–1.4 s to import (tech.md) — every
LlamaIndex import lives inside a function body. Only a ``TYPE_CHECKING`` import
sits at module level, for annotations.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

from indexed.core.errors import UnknownVectorStoreError

if TYPE_CHECKING:
    from pathlib import Path

    import numpy as np
    from llama_index.core import StorageContext

    from indexed.core.v2.manifest import V2Manifest


def known_vector_stores() -> frozenset[str]:
    """Vector-store ids this installation can construct and load.

    ``simple`` (SimpleVectorStore) is the default; the rest are external search
    indexes over the same local collection (``backends.py``).
    """
    from indexed.core.v2.backends import BACKENDS

    return frozenset({"simple", *BACKENDS})


def new_storage_context() -> "StorageContext":
    """A fresh StorageContext for CREATE (SimpleVectorStore + default stores)."""
    from llama_index.core import StorageContext
    from llama_index.core.vector_stores.simple import SimpleVectorStore

    return StorageContext.from_defaults(vector_store=SimpleVectorStore())


def load_storage_context(
    persist_dir: "Path", manifest: "V2Manifest", *, skip_graph: bool = False
) -> "StorageContext":
    """Load a persisted StorageContext, dispatching on the recorded store (R9).

    ``simple`` → ``StorageContext.from_defaults(persist_dir=...)`` (reads
    ``storage/{docstore,index_store,default__vector_store}.json``). Any other
    recorded store → :class:`~indexed.core.errors.UnknownVectorStoreError`,
    raised BEFORE any I/O or heavy import — fail loud, never a silent fallback.
    ``skip_graph`` leaves the link graph file unread and gives an empty one.
    """
    _require_known_store(manifest)

    from llama_index.core import StorageContext
    from llama_index.core.graph_stores.simple_labelled import SimplePropertyGraphStore

    return StorageContext.from_defaults(
        persist_dir=str(persist_dir),
        # A corrupt graph must not fail the vector update; write_links replaces it.
        property_graph_store=SimplePropertyGraphStore() if skip_graph else None,
    )


def _require_known_store(manifest: "V2Manifest") -> None:
    store = manifest.engine.vector_store
    if store not in known_vector_stores():
        raise UnknownVectorStoreError(store, known=known_vector_stores())


def load_search_data(
    persist_dir: "Path", manifest: "V2Manifest"
) -> "Tuple[Dict[str, Any], List[str], np.ndarray]":
    """``(chunks by node id, node ids, their vectors)`` — all a search reads.

    ``StorageContext`` decodes every float of every vector store through
    ``dataclasses_json``, which was ~80% of a query on the connector suite; the
    persisted JSON is read directly instead. Same fail-loud store dispatch.
    """
    _require_known_store(manifest)

    import numpy as np
    from llama_index.core.storage.docstore import SimpleDocumentStore

    docstore = SimpleDocumentStore.from_persist_path(str(persist_dir / "docstore.json"))
    if manifest.engine.vector_store != "simple":
        # The external store is queried, so the local vectors stay on disk.
        chunks = dict(docstore.docs)
        return chunks, list(chunks), np.empty((0, 0), dtype=np.float32)
    stored = json.loads(
        (persist_dir / "default__vector_store.json").read_text(encoding="utf-8")
    )
    embeddings = stored["embedding_dict"]
    # float32 is lossless: it is the precision the embedder produced.
    vectors = np.array(list(embeddings.values()), dtype=np.float32)
    return (
        dict(docstore.docs),
        list(embeddings),
        vectors if len(embeddings) else vectors.reshape(0, 0),
    )


def persist(storage_context: "StorageContext", storage_dir: "Path") -> None:
    """Persist ``storage_context`` into ``storage_dir`` (the ``storage/`` subdir).

    Thin wrapper centralizing the on-disk convention; core-v2/2c owns the
    build-aside staging + atomic rename-swap around it.
    """
    storage_context.persist(persist_dir=str(storage_dir))


__all__ = [
    "known_vector_stores",
    "load_search_data",
    "load_storage_context",
    "new_storage_context",
    "persist",
]
