"""Publication lock: a collection's files are never read while they are swapped.

Publishing renames the canonical directory away before the new one arrives. A reader
in between would find no collection. So a publisher holds this lock exclusively around
its renames, and every read of a collection's files holds it shared.

Rules that keep it free of deadlocks:

* Order: ``core.collection_guard`` first, then this lock.
* A thread holds the lock of one collection at a time. Do not wait for another thread
  or process while holding it.

Two files per collection: plain ``flock`` lets overlapping readers starve a writer, so
a publisher first takes the *gate*, which every reader must pass. The operating system
frees both when a process dies. Windows has no shared mode here and takes nothing.

Lock files are private to their owner (0600). Only a publisher, or a reader that owns the
store, creates them: files of another user would shut the owner out for good. So a reader
that is neither the owner nor root cannot open them and reads without the lock. So does
root, until the owner's first locked read or swap has created them.
"""

from __future__ import annotations

import errno
import os
import threading
from collections.abc import Generator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from unicodedata import normalize

LOCK_DIRECTORY = ".indexed-locks"

_POSIX = os.name == "posix"
_Key = tuple[int, int, str]


class _Held(threading.local):
    """This thread's hold. Not a ContextVar: ``asyncio.to_thread`` copies those."""

    key: _Key | None = None


_held = _Held()


def lock_name(collection: str) -> str:
    """Fold case, so aliases of one directory share a lock."""
    return normalize("NFC", collection.casefold())


def lock_file(lock_dir: Path, collection: str) -> Path:
    """The lock file of ``collection``; this module adds a suffix."""
    return lock_dir / sha256(os.fsencode(lock_name(collection))).hexdigest()


def holds_publication_lock() -> bool:
    """Whether this thread holds the lock of any collection."""
    return _held.key is not None


def _key(collection_dir: Path) -> _Key | None:
    try:
        store = collection_dir.parent.stat()
    except OSError:
        return None  # no store, so nothing to read or to lock
    return store.st_dev, store.st_ino, lock_name(collection_dir.name)


def _owns(store: Path) -> bool:
    try:
        return store.stat().st_uid == os.geteuid()
    except OSError:
        return False


def _open(collection_dir: Path, suffix: str, *, create: bool) -> int:
    lock_dir = collection_dir.parent / LOCK_DIRECTORY
    if create:
        lock_dir.mkdir(exist_ok=True)
    if lock_dir.is_symlink():
        raise OSError(f"Collection lock directory '{lock_dir}' is a symlink.")
    path = lock_file(lock_dir, collection_dir.name).with_suffix(suffix)
    flags = os.O_NOFOLLOW | (os.O_CREAT if create else 0)
    try:
        return os.open(path, os.O_RDWR | flags, 0o600)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW)


def _open_both(collection_dir: Path, *, create: bool) -> tuple[int, int]:
    """The gate and the data lock."""
    if create:
        # Data first: a reader that may not create files can then trust the gate.
        os.close(_open(collection_dir, ".data", create=True))
    gate = _open(collection_dir, ".gate", create=create)
    try:
        return gate, _open(collection_dir, ".data", create=create)
    except BaseException:
        os.close(gate)
        raise


def _take_shared(collection_dir: Path) -> int | None:
    """Pass the gate and share the data lock; ``None`` when the store has no locks."""
    import fcntl

    # A publisher creates its files before it renames, so an absent directory without
    # them is not a swap. Creating them would litter the store with mistyped names.
    create = os.path.lexists(collection_dir) and _owns(collection_dir.parent)
    gate = data = None
    try:
        gate, data = _open_both(collection_dir, create=create)
        fcntl.flock(gate, fcntl.LOCK_EX)
        fcntl.flock(data, fcntl.LOCK_SH)
        shared, data = data, None
        return shared
    except OSError:
        return None  # read-only, or another user's store
    finally:
        _release(data)
        _release(gate)


def _release(fd: int | None) -> None:
    if fd is None:
        return
    import fcntl

    try:
        # Explicit: a child that is still between fork and exec shares this lock.
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        os.close(fd)


@contextmanager
def reading(collection_dir: Path) -> Generator[None, None, None]:
    """Hold off a swap of ``collection_dir``, and wait for one that is under way."""
    key = _key(collection_dir) if _POSIX else None
    if key is None or _held.key == key:
        yield
        return
    if _held.key is not None:
        raise RuntimeError(
            f"Cannot read collection '{collection_dir.name}' while holding the "
            "publication lock of another collection."
        )
    fd = None
    try:
        fd = _take_shared(collection_dir)
        _held.key = key
        yield
    finally:
        _held.key = None
        _release(fd)


@contextmanager
def publishing(collection_dir: Path) -> Generator[None, None, None]:
    """Exclude every reader of ``collection_dir`` while it is swapped."""
    if not _POSIX:
        yield
        return
    if _held.key is not None:
        raise RuntimeError(
            f"Cannot publish collection '{collection_dir.name}' while holding a "
            "publication lock."
        )
    import fcntl

    gate = data = None
    try:
        gate, data = _open_both(collection_dir, create=True)
        fcntl.flock(gate, fcntl.LOCK_EX)
        fcntl.flock(data, fcntl.LOCK_EX)
        _held.key = _key(collection_dir)
        yield
    finally:
        _held.key = None
        _release(data)
        _release(gate)


__all__ = [
    "LOCK_DIRECTORY",
    "holds_publication_lock",
    "lock_file",
    "lock_name",
    "publishing",
    "reading",
]
