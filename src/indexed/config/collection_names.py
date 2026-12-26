"""Collection name rules: valid names, stable ids and reserved storage names."""

import os
import re
from collections.abc import Iterator
from pathlib import Path

#: A stable collection id (``uuid4().hex``).
STABLE_ID = re.compile(r"^[0-9a-f]{32}$")

#: The previous index, moved aside while its replacement is renamed into place.
_TRASH = re.compile(r"(?P<name>.+)\.trash-\d+")
_INTERNAL_GENERATION = re.compile(r"\.(?:tmp|trash)-\d+|\.v1-backup$")


def internal_collection_name(name: str) -> bool:
    return name in {".indexed-migrations", ".indexed-locks", ".recovery"} or bool(
        _INTERNAL_GENERATION.search(name)
    )


def _names_by_directory(store: Path) -> Iterator[tuple[str, str]]:
    if not store.is_dir():
        return
    for entry in os.listdir(store):
        strand = _TRASH.fullmatch(entry)
        name = strand["name"] if strand else entry
        if not internal_collection_name(name):
            yield name, entry


def stored_names(store: Path) -> list[str]:
    """Every name ``store`` may hold, sorted; check each under its publication lock.

    A collection that is being swapped has only its ``.trash-`` directory, and must
    not be left out of a listing.
    """
    return sorted({name for name, _entry in _names_by_directory(store)})


def trash_directories(store: Path, name: str) -> list[Path]:
    """Where a swap put the previous index of ``name``."""
    return [
        store / entry
        for found, entry in _names_by_directory(store)
        if found == name and entry != name
    ]


def may_hold_password(name: str) -> bool:
    """Whether ``name`` has the form ``user:password@host``."""
    return bool(re.search(":.*@", name, re.DOTALL))


def is_valid_collection_name(name: str) -> bool:
    """Whether ``name`` is a single, unreserved directory name."""
    return (
        bool(name)
        and Path(name).name == name
        and name not in {".", ".."}
        and not ("\\" in name or "\0" in name or internal_collection_name(name))
    )
