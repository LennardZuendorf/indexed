"""Read a collection's manifest and classify its storage format."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from indexed.core.errors import UnknownEngineVersionError
from indexed.utils.publish_lock import reading

EngineVersion = Literal["1", "2"]


def read_collection_manifest(collection_path: Path) -> dict:
    """Read the manifest without loading an index or resolving a source."""
    manifest_path = collection_path / "manifest.json"
    try:
        with reading(collection_path):
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"Could not read manifest for collection {collection_path.name}: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise ValueError(
            f"Could not read manifest for collection {collection_path.name}: "
            "manifest is not a JSON object"
        )
    return raw


def detect_engine_version(collection_path: Path) -> EngineVersion:
    """Classify unmarked and explicitly marked collections."""
    raw = read_collection_manifest(collection_path)
    version = raw.get("version", "1")
    if version == "1":
        return "1"
    if version == "2":
        return "2"
    raise UnknownEngineVersionError(
        found=version, path=str(collection_path / "manifest.json")
    )


__all__ = ["EngineVersion", "detect_engine_version"]
