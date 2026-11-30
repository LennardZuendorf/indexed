"""Read one document's chunks from a v1 collection for ``expand`` (#219).

This is a file read, not a search: it needs neither FAISS nor an embedding
model. v1's reverse ``indexToDocument`` mapping is not written by every
collection, so the document is located through the forward
``index_document_mapping.json`` that the indexer always writes.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from indexed.core.expand import DocumentWindow, WindowChunk
from indexed.core.v1.config_models import get_default_collections_path
from indexed.core.v1.engine.persisters.disk_persister import DiskPersister


def _find_document_entry(mapping: Any, document_id: str) -> Optional[dict]:
    """The first mapping entry whose ``documentId`` names ``document_id``."""
    if isinstance(mapping, dict):
        entries = list(mapping.values())
    elif isinstance(mapping, list):
        entries = mapping
    else:
        return None
    for entry in entries:
        if isinstance(entry, dict) and entry.get("documentId") == document_id:
            return entry
    return None


def expand_document(
    collection: str,
    document_id: str,
    *,
    collections_path: Optional[str] = None,
) -> Optional[DocumentWindow]:
    """A v1 document's chunks, or ``None`` when it is not in the collection."""
    base_path = collections_path or str(get_default_collections_path())
    persister = DiskPersister(base_path=base_path)

    manifest = json.loads(persister.read_text_file(f"{collection}/manifest.json"))
    reader = manifest.get("reader") or {}
    if not isinstance(reader, dict):
        reader = {}
    source_type = reader.get("type")

    mapping = json.loads(
        persister.read_text_file(f"{collection}/indexes/index_document_mapping.json")
    )
    entry = _find_document_entry(mapping, document_id)
    if entry is None:
        return None

    document = json.loads(persister.read_text_file(entry["documentPath"]))
    document_url = entry.get("documentUrl") or document.get("url", "")

    chunks = []
    for number, chunk in enumerate(document.get("chunks") or []):
        text = chunk.get("indexedData", "")
        if not isinstance(text, str):
            text = str(text)
        metadata = chunk.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}
        chunks.append(WindowChunk(number=number, text=text, metadata=metadata))

    return DocumentWindow(
        collection=collection,
        document_id=document_id,
        document_url=document_url if isinstance(document_url, str) else "",
        source_type=source_type if isinstance(source_type, str) else None,
        reader=reader,
        chunks=chunks,
    )


__all__ = ["expand_document"]
