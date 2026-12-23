"""Read the shared store's collection registry and old workspace pointers.

Issue #346 gave collections in the GLOBAL store a stable id. Nothing writes
these files any more, but an ``indexed.toml`` may list such an id:

* ``<global>/data/registry.json`` — one record per registered collection.
* ``<workspace>/.indexed/collections.json`` — the deprecated pointer file: the
  collections root this workspace reads.

Import rules: this is the ``config`` layer, so it may not import ``core``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .errors import StorageError
from .storage import get_global_root

REGISTRY_VERSION = "1"
REGISTRY_FILENAME = "registry.json"
POINTER_FILENAME = "collections.json"


class CollectionRegistryError(StorageError):
    """Raised when the collection registry cannot be read or trusted."""


def read_json(path: Path, *, what: str) -> Optional[dict]:
    """Read a versioned JSON file, or ``None`` when it does not exist.

    A file that exists but cannot be parsed, or whose ``version`` is not one we
    understand, raises: treating it as empty would report every listed id as
    unknown.
    """
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CollectionRegistryError(f"Cannot read {what} at '{path}': {exc}") from exc
    if not isinstance(raw, dict):
        raise CollectionRegistryError(
            f"Malformed {what} at '{path}': expected a JSON object."
        )
    version = str(raw.get("version", ""))
    if version != REGISTRY_VERSION:
        raise CollectionRegistryError(
            f"Unsupported {what} version {version!r} at '{path}' "
            f"(this indexed understands {REGISTRY_VERSION!r})."
        )
    return raw


@dataclass(frozen=True)
class CollectionRecord:
    """The identity of one collection in the global store."""

    id: str
    name: str

    @classmethod
    def from_disk(cls, raw: dict) -> "CollectionRecord":
        """Rebuild a record from its id and the directory it opens."""
        for key in ("id", "name"):
            if key not in raw:
                raise CollectionRegistryError(
                    f"Registry entry is missing required key {key!r}: {raw!r}"
                )
        path = raw.get("path")
        # A renamed collection kept its old name in `name`; the directory is right.
        name = Path(path).name if isinstance(path, str) else ""
        return cls(id=str(raw["id"]), name=name or str(raw["name"]))


class CollectionRegistry:
    """The registry of collections living in the global store.

    ``global_root`` defaults to ``~/.indexed`` resolved at call time (never at
    import time), so HOME isolation in tests moves it with everything else.
    """

    def __init__(self, global_root: Optional[Path] = None) -> None:
        self._global_root = global_root

    @property
    def path(self) -> Path:
        """Path of the registry file (``<global>/data/registry.json``)."""
        root = self._global_root or get_global_root()
        return root / "data" / REGISTRY_FILENAME

    def records(self) -> list[CollectionRecord]:
        """All registered collections, in file order."""
        raw = read_json(self.path, what="registry")
        if raw is None:
            return []
        entries = raw.get("collections")
        if not isinstance(entries, list):
            raise CollectionRegistryError(
                f"Malformed registry at '{self.path}': 'collections' must be a list."
            )
        records = [CollectionRecord.from_disk(entry) for entry in entries]
        ids = [record.id for record in records]
        if len(set(ids)) != len(ids):
            raise CollectionRegistryError(
                f"Malformed registry at '{self.path}': duplicate collection ids."
            )
        return records

    def find(self, name: str) -> Optional[CollectionRecord]:
        """The record for a collection name, or ``None``."""
        for record in self.records():
            if record.name == name:
                return record
        return None

    def by_id(self, collection_id: str) -> Optional[CollectionRecord]:
        """The record with this stable id, or ``None``."""
        for record in self.records():
            if record.id == collection_id:
                return record
        return None


class WorkspacePointers:
    """The deprecated per-workspace pointer file (``./.indexed/collections.json``)."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)

    @property
    def path(self) -> Path:
        """Path of the pointer file inside the workspace."""
        return self.workspace / ".indexed" / POINTER_FILENAME

    def shared_root(self) -> Optional[Path]:
        """The collections root this workspace points at, if it is usable.

        Returns ``None`` when there is no pointer, no recorded root, or the
        recorded root has since disappeared — callers then fall back to the
        workspace's own storage rather than failing a search outright.
        """
        raw = read_json(self.path, what="workspace pointers") or {}
        root = raw.get("collections_root")
        if not root:
            return None
        candidate = Path(str(root))
        return candidate if candidate.is_dir() else None
