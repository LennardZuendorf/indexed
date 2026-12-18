"""Disk operations for migrating a legacy collection."""

import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any

from indexed.core.errors import CoreV2Error


def directory_fingerprint(directory: Path) -> str:
    """Hash relative names and contents without following symlinks."""
    digest = hashlib.sha256()
    if directory.is_symlink() or not directory.is_dir():
        raise CoreV2Error(f"Expected a collection directory at '{directory}'.")
    for path in sorted(directory.rglob("*")):
        mode = path.lstat().st_mode
        rel = os.fsencode(path.relative_to(directory))
        digest.update(len(rel).to_bytes(8, "big"))
        digest.update(rel)
        if stat.S_ISDIR(mode):
            digest.update(b"d")
        elif stat.S_ISREG(mode):
            digest.update(b"f")
            with path.open("rb") as file:
                digest.update(hashlib.file_digest(file, "sha256").digest())
        else:
            raise CoreV2Error(f"Unsupported migration entry '{path}'.")
    return digest.hexdigest()


def rename_exclusive(source: Path, destination: Path) -> None:
    """Rename without replacing an existing entry, including an empty directory."""
    if os.name == "nt":
        os.rename(source, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(os.fsencode(source), os.fsencode(destination), 4)
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        result = libc.renameat2(
            -100, os.fsencode(source), -100, os.fsencode(destination), 1
        )
    else:
        raise OSError(errno.ENOTSUP, "Exclusive rename unavailable", str(destination))
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


def sync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_tree(root: Path) -> None:
    for current, _, filenames in os.walk(root, topdown=False):
        directory = Path(current)
        for filename in filenames:
            with (directory / filename).open("rb") as file:
                os.fsync(file.fileno())
        sync_directory(directory)
    sync_directory(root.parent)


def files_scope_is_known(reader: dict[str, Any]) -> bool:
    """Recognize legacy files manifests with every scope-setting recorded."""
    root = reader.get("basePath")
    if reader.get("type") != "localFiles" or not isinstance(root, str):
        return False
    if not Path(root).is_absolute() or not isinstance(
        reader.get("respectGitignore"), bool
    ):
        return False
    tracking = reader.get("changeTracking")
    if not isinstance(tracking, str) or tracking not in (
        "auto",
        "git",
        "content_hash",
        "mtime",
        "none",
    ):
        return False
    # The files connector substitutes defaults for empty includes or excluded dirs.
    # Shipped v1 readers record their effective include patterns and excluded dirs.
    for key in ("includePatterns", "excludePatterns", "excludedDirs"):
        values = reader.get(key)
        if not isinstance(values, list) or not all(
            isinstance(item, str) for item in values
        ):
            return False
    return bool(reader["includePatterns"] and reader["excludedDirs"])


def tracker_state(collection_dir: Path, document_ids: set[str]) -> bytes | None:
    """Check that the tracker can account for deletions from the old snapshot."""
    state_path = collection_dir / "state.json"
    if state_path.is_symlink() or not state_path.is_file():
        return None
    data = state_path.read_bytes()
    try:
        raw = json.loads(data)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    hashes = raw.get("file_hashes")
    sizes = raw.get("file_sizes")
    if not isinstance(hashes, dict) or not document_ids <= hashes.keys():
        return None
    if not all(isinstance(value, str) for value in hashes.values()):
        return None
    if sizes is not None and (
        not isinstance(sizes, dict)
        or not all(type(value) is int for value in sizes.values())
    ):
        return None
    return data
