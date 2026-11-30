"""Read and write the collection manifest."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any


class ManifestError(ValueError):
    """A stored manifest is unreadable or violates the path contract."""


class Manifest:
    """The collection identity stored beside its index."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    @classmethod
    def load(cls, path: Path) -> "Manifest":
        """Load a manifest and normalize every stored document path."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ManifestError(f"cannot read manifest {path}: {exc}") from exc
        for document in data.get("documents", []):
            document["path"] = _posix(document.get("path", ""))
        return cls(data)

    def to_dict(self) -> dict[str, Any]:
        return dict(self._data)


def _posix(value: str) -> str:
    """Return a POSIX relative path, or raise a typed error.

    Backslashes are normalized on every platform; absolute paths and parent
    segments are rejected because a collection may only reference its own
    base directory.
    """
    text = value.replace("\\", "/")
    path = PurePosixPath(text)
    if path.is_absolute() or ".." in path.parts or not text:
        raise ManifestError(f"path is not a relative POSIX path: {value!r}")
    return path.as_posix()
