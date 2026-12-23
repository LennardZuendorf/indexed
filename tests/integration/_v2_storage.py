"""Reopen the persisted v2 chunks written by system tests."""

import json
from pathlib import Path

from indexed.core.v2.manifest import V2Manifest
from indexed.core.v2.stores import load_storage_context


def stored_chunks(collection: Path) -> tuple[V2Manifest, dict[str, list[str]]]:
    manifest = V2Manifest.from_disk(
        json.loads((collection / "manifest.json").read_text(encoding="utf-8"))
    )
    storage = load_storage_context(collection / "storage", manifest)
    chunks: dict[str, list[str]] = {}
    for node in storage.docstore.docs.values():
        chunks.setdefault(node.metadata["source_id"], []).append(node.get_content())
    return manifest, chunks
