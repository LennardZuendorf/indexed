"""On-disk coordination for collection mutations and legacy upgrades."""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Generator
from unicodedata import normalize

from indexed.config.collection_names import internal_collection_name
from indexed.core.errors import CoreV2Error

MIGRATION_FIELD = "legacyMigration"
MIGRATION_DIRECTORY = ".indexed-migrations"
LOCK_DIRECTORY = ".indexed-locks"
_LockKey = tuple[int, int, str]
_held_locks: ContextVar[frozenset[_LockKey]] = ContextVar(
    "collection_mutation_locks", default=frozenset()
)


def validate_collection_name(name: str) -> None:
    if (
        not name
        or Path(name).name != name
        or name in {".", ".."}
        or ("\\" in name or "\0" in name or internal_collection_name(name))
    ):
        raise CoreV2Error(f"Invalid collection name {name!r}.")


def path_exists(path: Path) -> bool:
    """Include dangling symlinks in collision checks."""
    return path.exists() or path.is_symlink()


def same_filesystem_entry(first: Path, second: Path) -> bool:
    if first == second:
        return True
    try:
        return first.samefile(second)
    except (FileNotFoundError, NotADirectoryError):
        return False


def migration_staging_path(collection_dir: Path) -> Path:
    return collection_dir.parent / MIGRATION_DIRECTORY / collection_dir.name


def migration_backup_path(collection_dir: Path) -> Path:
    return collection_dir.with_name(f"{collection_dir.name}.v1-backup")


def assert_no_migration_artifacts(
    collection_dir: Path, *, include_backup: bool = False
) -> None:
    staging = migration_staging_path(collection_dir)
    backup = migration_backup_path(collection_dir)
    candidates = [staging.parent] if staging.parent.is_symlink() else [staging]
    if include_backup or not path_exists(collection_dir):
        candidates.append(backup)
    for path in candidates:
        if path_exists(path):
            raise CoreV2Error(
                f"Collection '{collection_dir.name}' has migration data at '{path}'. "
                "Keep the retained data and resolve the migration before changing "
                "this collection."
            )


def assert_live_scope(collection_dir: Path) -> None:
    manifest_path = collection_dir / "manifest.json"
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if MIGRATION_FIELD not in raw:
        return
    metadata = raw[MIGRATION_FIELD]
    if not isinstance(metadata, dict) or metadata.get("liveScope") is not True:
        raise CoreV2Error(
            f"Collection '{collection_dir.name}' is a migrated snapshot. Its "
            "recorded source scope could not be verified for live updates. "
            "Rebuild under a new name with explicit source settings."
        )
    assert_files_source_root(raw.get("reader"))


def assert_files_source_root(reader: object) -> None:
    """Revalidate the root before opening a migrated files source."""
    root = reader.get("basePath") if isinstance(reader, dict) else None
    if not isinstance(root, str) or not Path(root).is_absolute():
        raise CoreV2Error("The migrated files source has no recorded absolute root.")
    path = Path(root)
    try:
        if path.resolve(strict=True) == path and path.is_dir():
            return
    except (OSError, RuntimeError):
        pass
    raise CoreV2Error(
        f"The recorded files root '{path}' is missing or resolves to a different "
        "directory. Restore the recorded root or rebuild under a new name "
        "with explicit source settings."
    )


def assert_relocation_inactive(collection_dir: Path) -> None:
    """Keep a format change out of a started but incomplete storage relocation."""
    from indexed.config.collections_registry import CollectionRegistry, JOURNAL_FILENAME

    canonical = collection_dir.resolve()
    data_dirs = {CollectionRegistry().data_dir, canonical.parent.parent}
    stem = Path(JOURNAL_FILENAME).stem
    for data_dir in data_dirs:
        for path in data_dir.glob(f"{stem}*.json"):
            try:
                journal = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise CoreV2Error(
                    f"Cannot verify pending storage relocation at '{path}'."
                ) from exc
            if not isinstance(journal, dict) or journal.get("completed_at"):
                continue
            steps = journal.get("steps")
            if not isinstance(steps, list):
                raise CoreV2Error(
                    f"Cannot verify pending storage relocation at '{path}'."
                )
            for step in steps:
                if not isinstance(step, dict) or not all(
                    isinstance(step.get(field), str) for field in ("source", "target")
                ):
                    raise CoreV2Error(
                        f"Cannot verify pending storage relocation at '{path}'."
                    )
                if step.get("state") in {"linked", "rolled_back"}:
                    continue
                if any(
                    same_filesystem_entry(Path(step[field]).resolve(), canonical)
                    for field in ("source", "target")
                ):
                    raise CoreV2Error(
                        f"Collection '{collection_dir.name}' is in an unfinished "
                        f"storage relocation at '{path}'. Resume or roll it back first."
                    )


def _lock_file(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)


@contextmanager
def collection_guard(*paths: Path) -> Generator[None]:
    """Lock canonical collection paths in a consistent order across processes."""
    targets: dict[_LockKey, Path] = {}
    for path in paths:
        validate_collection_name(path.name)
        if path.is_symlink():
            raise CoreV2Error(f"Collection '{path}' is a symlink.")
        lock_dir = path.parent.resolve() / LOCK_DIRECTORY
        lock_dir.mkdir(parents=True, exist_ok=True)
        if lock_dir.is_symlink():
            raise CoreV2Error(f"Collection lock directory '{lock_dir}' is a symlink.")
        identity = lock_dir.stat()
        # Fold names before the collection exists so case aliases share a lock.
        lock_name = normalize("NFC", path.name.casefold())
        key = identity.st_dev, identity.st_ino, lock_name
        targets.setdefault(key, lock_dir / sha256(os.fsencode(lock_name)).hexdigest())

    held = _held_locks.get()
    with ExitStack() as stack:
        for key in sorted(targets.keys() - held):
            lock_path = targets[key]
            if lock_path.is_symlink():
                raise CoreV2Error(f"Collection lock file '{lock_path}' is a symlink.")
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(lock_path, flags, 0o600)
            stack.callback(os.close, fd)
            _lock_file(fd)
        for path in paths:
            if path.is_symlink():
                raise CoreV2Error(f"Collection '{path}' is a symlink.")
        token = _held_locks.set(held.union(targets))
        try:
            yield
        finally:
            _held_locks.reset(token)
