"""Read one document's chunks from a v2 docstore for ``expand`` (#219).

A v2 collection keeps no ``documents/<id>.json``; the docstore is the source of
truth. Expand reads already-indexed text, so it must never resolve an embedding
model or build a ``VectorStoreIndex`` — only the persisted docstore is opened.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from indexed.core.expand import DocumentWindow, WindowChunk
from indexed.core.v2._common import collections_base


def _load_docstore(storage_dir: Path) -> Any:
    """Load only a v2 collection's document store, without an embed model."""
    from llama_index.core import StorageContext

    try:
        storage_context = StorageContext.from_defaults(persist_dir=str(storage_dir))
        return storage_context.docstore
    except Exception:
        # A store that needs more state than the docstore: read the JSON directly.
        from llama_index.core.storage.docstore import SimpleDocumentStore

        return SimpleDocumentStore.from_persist_path(str(storage_dir / "docstore.json"))


def expand_document(
    collection: str,
    document_id: str,
    *,
    collections_path: Optional[str] = None,
) -> Optional[DocumentWindow]:
    """A v2 document's chunks, or ``None`` when the docstore does not know it."""
    from indexed.core.v2.adapter import RESERVED_METADATA_KEYS
    from indexed.core.v2.manifest import V2Manifest

    collection_dir = collections_base(collections_path) / collection
    raw_manifest = json.loads(
        (collection_dir / "manifest.json").read_text(encoding="utf-8")
    )
    manifest = V2Manifest.from_disk(raw_manifest)

    docstore = _load_docstore(collection_dir / "storage")
    info = docstore.get_ref_doc_info(document_id)
    if info is None:
        return None

    chunks: list[tuple[int, WindowChunk, Any]] = []
    for position, node_id in enumerate(info.node_ids or []):
        node = docstore.get_node(node_id)
        if node is None:
            continue
        metadata = dict(node.metadata or {})
        number = metadata.get("chunk_number")
        if isinstance(number, bool) or not isinstance(number, int):
            number = position
        original = {
            key: value
            for key, value in metadata.items()
            if key not in RESERVED_METADATA_KEYS
        }
        chunks.append(
            (
                number,
                WindowChunk(
                    number=number,
                    text=node.get_content(),
                    metadata=original,
                ),
                metadata,
            )
        )

    chunks.sort(key=lambda item: item[0])
    document_url = ""
    if chunks:
        document_url = str(chunks[0][2].get("url") or "")

    return DocumentWindow(
        collection=collection,
        document_id=document_id,
        document_url=document_url,
        source_type=manifest.reader.type,
        reader=manifest.reader.model_dump(),
        chunks=[item[1] for item in chunks],
    )


__all__ = ["expand_document"]
