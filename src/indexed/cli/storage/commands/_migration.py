"""Move a workspace's local collections into the shared global store (#346).

The contract, in one place:

* **Plan.** Enumerate the workspace's local collections (through the facade, so
  engine detection and the reserved-directory exclusions are the production
  ones), fingerprint each, and decide what would happen to it.
* **Migrate.** Journal every step to ``<global>/data/registry-migration-<ws>.json``
  BEFORE touching data, then move -> register -> select. Every step is
  idempotent and every step is reconcilable from the filesystem, so a run
  killed mid-way resumes instead of duplicating or losing a collection. The
  "select" step adds the collection's stable id to the committed
  ``indexed.toml`` at the Git worktree root (#344) — the repository's own
  artifact, not a workspace pointer.
* **Roll back.** Reverse the journal: make the local copy complete, then delete a
  shared directory, a registry record or a definition entry only if this migration
  put it there and no other workspace uses it. Everything else stays: a collection
  that was *adopted* is restored by copying the shared one.

Fingerprints answer "is this the same collection?" in one of two modes
(``--verify``). ``structural`` (the default) is manifest bytes plus the sorted
file list with sizes: cheap on a multi-GB FAISS index, but two collections whose
files share names and sizes look identical. ``hash`` adds a streamed SHA-256 of
every file, so it refuses a same-size, different-bytes copy and a move that
corrupted a payload — at the cost of reading the whole tree.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Generator, Optional

from indexed.config.collections_registry import (
    REGISTRY_VERSION,
    CollectionRecord,
    CollectionRegistry,
    WorkspacePointers,
    new_collection_id,
    utc_now,
    write_json_atomic,
)
from indexed.config.errors import StorageError
from indexed.config.storage import get_collections_path, get_local_root
from indexed.config.workspace_selection import (
    SELECTION_FILENAME,
    add_collection,
    already_selects,
    find_git_root,
    load_definition,
    remove_collection,
)

COLLISION_POLICIES = ("abort", "adopt", "rename")
VERIFY_MODES = ("structural", "hash")
HASH_CHUNK_BYTES = 1024 * 1024
_MAX_NAMED_DIFFERENCES = 5

logger = logging.getLogger(__name__)


class MigrationError(StorageError):
    """A migration step cannot proceed; the journal explains where it stopped."""


@dataclass(frozen=True)
class CollectionPlan:
    """What would happen to one local collection."""

    name: str
    engine: str
    source: str
    target: str
    size_bytes: int
    fingerprint: str
    action: str  # "move" | "adopt" | "conflict"
    collision: Optional[str] = None

    def to_dict(self) -> dict:
        """Plain dict for ``--simple-output`` and the journal."""
        return {
            "name": self.name,
            "engine": self.engine,
            "source": self.source,
            "target": self.target,
            "size_bytes": self.size_bytes,
            "action": self.action,
            "collision": self.collision,
        }


@dataclass(frozen=True)
class MigrationReport:
    """Outcome of a plan/migrate/rollback run (the CLI renders it)."""

    action: str  # "plan" | "migrate" | "rollback" | "noop"
    dry_run: bool
    workspace: str
    local_collections: str
    global_collections: str
    collections: tuple[CollectionPlan, ...] = field(default_factory=tuple)
    resumed: bool = False
    collisions: int = 0
    affected_bytes: int = 0
    messages: tuple[str, ...] = field(default_factory=tuple)
    verify: Optional[str] = "structural"  # None: a rollback has no mode

    def to_dict(self) -> dict:
        """JSON-ready payload shared by the JSON renderer and the tests."""
        return {
            "status": self.action,
            "dry_run": self.dry_run,
            "workspace": self.workspace,
            "local_collections": self.local_collections,
            "global_collections": self.global_collections,
            "resumed": self.resumed,
            "verify": self.verify,
            "collisions": self.collisions,
            "affected_bytes": self.affected_bytes,
            "collections": [plan.to_dict() for plan in self.collections],
            "messages": list(self.messages),
        }


# --- discovery / fingerprints ------------------------------------------------


def _check_verify(verify: str) -> str:
    if verify not in VERIFY_MODES:
        raise MigrationError(
            f"Unknown verify mode {verify!r}; choose one of {', '.join(VERIFY_MODES)}."
        )
    return verify


def _hash_file(path: Path) -> str:
    """SHA-256 of a file, read in bounded chunks (indexes run to many GB)."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _scan(path: Path, verify: str) -> dict[str, str]:
    """``relative path -> "size"`` (structural) or ``"size:sha256"`` (hash)."""
    entries: dict[str, str] = {}
    for entry in sorted(p for p in path.rglob("*") if p.is_file()):
        described = str(entry.stat().st_size)
        if verify == "hash":
            described = f"{described}:{_hash_file(entry)}"
        entries[entry.relative_to(path).as_posix()] = described
    return entries


def _fingerprint(path: Path, entries: dict[str, str]) -> str:
    digest = hashlib.sha256()
    manifest = path / "manifest.json"
    digest.update(manifest.read_bytes() if manifest.is_file() else b"")
    for relative, described in entries.items():
        digest.update(f"{relative}\0{described}\n".encode())
    return digest.hexdigest()


def fingerprint_collection(path: Path, verify: str = "structural") -> str:
    """Fingerprint a collection: manifest bytes plus per-file size (and hash)."""
    return _fingerprint(path, _scan(path, _check_verify(verify)))


def _differences(first: dict[str, str], second: dict[str, str]) -> str:
    """A bounded ``(differs in: a, b)`` suffix naming what does not match."""
    names = sorted(
        name
        for name in first.keys() | second.keys()
        if first.get(name) != second.get(name)
    )
    if not names:
        return ""
    shown = ", ".join(names[:_MAX_NAMED_DIFFERENCES])
    more = len(names) - _MAX_NAMED_DIFFERENCES
    tail = f", +{more} more" if more > 0 else ""
    return f" (differs in: {shown}{tail})"


def _tree_size(path: Path) -> int:
    if not path.is_dir():
        return 0
    return sum(entry.stat().st_size for entry in path.rglob("*") if entry.is_file())


def _describe_local(collections_path: Path) -> dict[str, str]:
    """``name -> engine`` for the workspace's local collections, via the facade.

    The facade owns engine detection and the reserved-sibling exclusions, so a
    migration can never see a collection the CLI cannot see. A directory the
    facade refuses to classify is a hard error here: silently skipping it would
    leave data behind while the workspace is repointed at the shared store.
    """
    from indexed.config.collection_names import internal_collection_name
    from indexed.core.collection_guard import MIGRATION_DIRECTORY
    from indexed.core.engine import engine_descriptors

    if not collections_path.is_dir():
        return {}
    staging = collections_path / MIGRATION_DIRECTORY
    if (
        staging.is_symlink()
        or (staging.is_dir() and any(staging.iterdir()))
        or any(collections_path.glob("*.v1-backup"))
    ):
        raise MigrationError(
            "The local store contains retained v1 backups or interrupted format "
            "migrations. Resolve them before relocating this store."
        )
    candidates = sorted(
        child.name
        for child in collections_path.iterdir()
        if child.is_dir() and (child / "manifest.json").is_file()
    )
    names = [name for name in candidates if not internal_collection_name(name)]
    descriptors = engine_descriptors(names, collections_path=str(collections_path))
    described = {
        descriptor.name: descriptor.engine_version for descriptor in descriptors
    }
    unreadable = [name for name in candidates if name not in described]
    if unreadable:
        raise MigrationError(
            "Cannot classify collection(s) "
            + ", ".join(f"'{name}'" for name in unreadable)
            + " — their manifests are unreadable or carry an unknown version. "
            "Fix or remove them before migrating."
        )
    return described


def _relative_collection_path(global_collections: Path, target: Path) -> str:
    """The ``collections/<name>`` path recorded in the registry."""
    return target.relative_to(global_collections.parent).as_posix()


def _require_distinct_stores(source: Path, target: Path) -> None:
    from indexed.core.collection_guard import same_filesystem_entry

    source = source.resolve()
    target = target.resolve()
    if any(
        same_filesystem_entry(path, target) for path in (source, *source.parents)
    ) or any(same_filesystem_entry(path, source) for path in target.parents):
        raise MigrationError(
            f"Storage relocation requires distinct, non-overlapping stores. "
            f"Resolved paths are '{source}' and '{target}'."
        )


# --- planning ----------------------------------------------------------------


def plan(
    workspace: Path,
    *,
    on_collision: str = "abort",
    registry: Optional[CollectionRegistry] = None,
    verify: str = "structural",
) -> MigrationReport:
    """Describe what ``migrate`` would do. Reads only — never writes."""
    _check_verify(verify)
    if on_collision not in COLLISION_POLICIES:
        raise MigrationError(
            f"Unknown collision policy {on_collision!r}; "
            f"choose one of {', '.join(COLLISION_POLICIES)}."
        )
    workspace = Path(workspace)
    local_collections = get_collections_path(get_local_root(workspace))
    global_root = (registry or CollectionRegistry()).global_root
    global_collections = get_collections_path(global_root)
    _require_distinct_stores(local_collections, global_collections)
    described = _describe_local(local_collections)

    plans: list[CollectionPlan] = []
    for name in sorted(described):
        source = local_collections / name
        source_entries = _scan(source, verify)
        fingerprint = _fingerprint(source, source_entries)
        target = global_collections / name
        action = "move"
        collision = None
        if target.exists():
            target_entries = _scan(target, verify)
            existing = _fingerprint(target, target_entries)
            if described[name] == "1" and verify != "hash" and existing == fingerprint:
                # Adopting legacy data can delete the only copy of indexed content.
                source_entries = _scan(source, "hash")
                target_entries = _scan(target, "hash")
                same_contents = source_entries == target_entries
            else:
                same_contents = existing == fingerprint
            if same_contents:
                action = "conflict"
                collision = (
                    f"an identical copy is already in the shared store at '{target}'"
                )
                if on_collision == "adopt":
                    action = "adopt"
            else:
                action = "conflict"
                collision = (
                    f"a DIFFERENT collection named '{name}' is already in the "
                    f"shared store at '{target}'"
                    f"{_differences(source_entries, target_entries)}"
                )
                if on_collision == "rename":
                    suffix = fingerprint[:8]
                    renamed = global_collections / f"{name}-{suffix}"
                    if renamed.exists():
                        action = "conflict"
                        collision = (
                            f"{collision}; the fallback name '{renamed.name}' is "
                            f"taken too"
                        )
                    else:
                        target = renamed
                        action = "move"
                        collision = f"renamed to '{target.name}' ({collision})"
        plans.append(
            CollectionPlan(
                name=name,
                engine=described[name],
                source=str(source),
                target=str(target),
                size_bytes=_tree_size(source),
                fingerprint=fingerprint,
                action=action,
                collision=collision,
            )
        )

    return MigrationReport(
        action="plan",
        dry_run=True,
        workspace=str(workspace.resolve()),
        local_collections=str(local_collections),
        global_collections=str(global_collections),
        collections=tuple(plans),
        collisions=sum(1 for item in plans if item.action == "conflict"),
        affected_bytes=sum(item.size_bytes for item in plans),
        verify=verify,
    )


# --- journal -----------------------------------------------------------------


def _load_journal(path: Path) -> Optional[dict]:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MigrationError(
            f"Cannot read the migration journal at '{path}': {exc}"
        ) from exc
    if str(raw.get("version")) != REGISTRY_VERSION:
        raise MigrationError(
            f"Unsupported migration journal version {raw.get('version')!r} at '{path}'."
        )
    return raw


def _save_journal(path: Path, journal: dict) -> None:
    write_json_atomic(path, journal)


def _shared_name(step: dict) -> str:
    """The collection's name in the shared store: its directory, also if renamed."""
    return Path(step["target"]).name


def _step_by_name(journal: dict) -> list[dict]:
    steps = journal.get("steps")
    if not isinstance(steps, list):
        raise MigrationError("Malformed migration journal: 'steps' must be a list.")
    return steps


# --- moving ------------------------------------------------------------------


def _partial_copy(path: Path) -> Path:
    # Discovery skips `.tmp-<digits>`; recovery sweeps only a hex suffix after it.
    return path.with_name(f"{path.name}.tmp-0-relocation")


def _discard_partial_copies(step: dict) -> None:
    for path in (Path(step["source"]), Path(step["target"])):
        if _partial_copy(path).is_dir():
            shutil.rmtree(_partial_copy(path))


def _copy_dir(source: Path, target: Path) -> None:
    """Copy a collection so that ``target`` is never seen half written."""
    partial = _partial_copy(target)
    if partial.is_dir():
        shutil.rmtree(partial)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, partial)
    if target.is_dir():
        shutil.rmtree(target)
    partial.rename(target)


def _move_dir(source: Path, target: Path) -> None:
    """Move a collection directory, creating the target's parent first."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.stat().st_dev == target.parent.stat().st_dev:
        shutil.move(str(source), str(target))
    else:
        _copy_dir(source, target)
        shutil.rmtree(source)


def _log_source_removed(step: dict, verify: str) -> None:
    """One line naming the check that justified deleting a local copy."""
    check = (
        "the content hash check (sha256 of every file)"
        if verify == "hash"
        else "the structural check (file names and sizes, not content)"
    )
    logger.info(
        "Removed local copy of '%s' at '%s': %s found it identical to the shared copy.",
        step["name"],
        step["source"],
        check,
    )


def _reconcile(
    step: dict,
    *,
    action: str,
    fingerprint: str,
    verify: str = "structural",
    save: Callable[[], None] = lambda: None,
) -> None:
    """Bring a step's recorded state in line with what is actually on disk."""
    state = step["state"]
    if state in ("linked", "rolled_back"):
        return
    source = Path(step["source"])
    target = Path(step["target"])
    source_exists = source.is_dir()
    target_exists = target.is_dir()

    if target_exists and not source_exists:
        if fingerprint_collection(target, verify) != fingerprint:
            raise MigrationError(f"Relocation destination '{target}' changed.")
        step["state"] = "moved"
        return
    if source_exists and not target_exists:
        if fingerprint_collection(source, verify) != fingerprint:
            raise MigrationError(f"Relocation source '{source}' changed.")
        step["state"] = "planned"
        return
    if source_exists and target_exists:
        source_print = fingerprint_collection(source, verify)
        target_print = fingerprint_collection(target, verify)
        if target_print == fingerprint:
            # Only an adoption the user chose may trust file names and sizes.
            structural = (
                action == "adopt"
                and step.get("engine") != "1"
                and verify == "structural"
                and source_print == fingerprint
            )
            if structural or (
                _scan(source, "hash").items() <= _scan(target, "hash").items()
            ):
                _log_source_removed(step, "structural" if structural else "hash")
                # Saved first: whoever put the shared copy there, rollback must keep it.
                step["action"] = "adopt"
                save()
                shutil.rmtree(source)
                step["state"] = "moved"
                return
        if not (target / "manifest.json").is_file():
            # Partial copy from a cross-device move; the source is intact.
            shutil.rmtree(target)
            step["state"] = "planned"
            return
        raise MigrationError(
            f"Both '{source}' and '{target}' hold a collection named "
            f"'{step['name']}' and they differ. Resolve this by hand — the "
            f"migration will not choose one."
        )
    raise MigrationError(
        f"Collection '{step['name']}' is nowhere to be found: neither "
        f"'{step['source']}' nor '{step['target']}' exists."
    )


def _verify_moved(step: dict) -> None:
    """Refuse to register a target whose bytes are not what was planned."""
    target = Path(step["target"])
    if fingerprint_collection(target, "hash") != step["fingerprint"]:
        raise MigrationError(
            f"The moved collection '{step['name']}' at '{target}' does not match "
            "the content hash taken before the move (a file changed or was "
            "corrupted in transit). It was not registered; re-run to retry the "
            "check, or --rollback to restore the original location."
        )


def _definition_root(workspace: Path) -> Path:
    """The Git worktree root the committed ``indexed.toml`` belongs to.

    A definition must belong to a repository: it is the portable artifact two
    clones share, so writing it into a bare directory would make it invisible
    to the next clone. Fail with the remedy instead of guessing a location.
    """
    root = find_git_root(workspace)
    if root is None:
        raise MigrationError(
            f"'{workspace}' is not inside a Git worktree. `indexed storage migrate` "
            "records the shared collections in a committed 'indexed.toml' at the "
            "repository root, so run it from the repository whose definition should "
            "list them."
        )
    return root


def _check_definition(root: Path) -> None:
    """Refuse an unreadable ``indexed.toml`` before any data moves."""
    path = root / SELECTION_FILENAME
    if path.is_file():
        load_definition(path)


def _adds_entry(root: Path, step: dict) -> bool:
    """Whether the id will be written into the definition."""
    path = root / SELECTION_FILENAME
    return not path.is_file() or not already_selects(
        load_definition(path), step["id"], name=_shared_name(step)
    )


def _record_at(
    registry: CollectionRegistry, target: Path, collection_id: Optional[str] = None
) -> Optional[CollectionRecord]:
    """The record of the shared directory, by preference the one with this id."""
    path = _relative_collection_path(target.parent, target)
    records = [record for record in registry.records() if record.path == path]
    preferred = [record for record in records if record.id == collection_id]
    return next(iter(preferred or records), None)


def _created_record(step: dict, record: CollectionRecord, workspace_key: str) -> bool:
    """Whether this migration made the record; older journals do not say it."""
    return step.get(
        "new_id",
        record.workspace == workspace_key and record.fingerprint == step["fingerprint"],
    )


def _claim_id(
    step: dict, registry: CollectionRegistry, root: Optional[Path], workspace_key: str
) -> None:
    """Give a step its id before any write, and note whether its record is new."""
    record = _record_at(registry, Path(step["target"]))
    definition = root / SELECTION_FILENAME if root else None
    step["new_id"] = record is None or (
        # An older release may have stopped between the registry and the journal.
        step["state"] != "planned"
        and _created_record(step, record, workspace_key)
        and not (
            definition
            and definition.is_file()
            and record.id in load_definition(definition).use
        )
    )
    step["id"] = record.id if record else new_collection_id()


def _used_elsewhere(
    registry: CollectionRegistry, journal_path: Path, workspace_key: str, target: Path
) -> bool:
    """Whether another workspace is linked to the shared copy or depends on it."""
    path = _relative_collection_path(target.parent, target)
    if any(
        set(record.linked_workspaces) - {workspace_key}
        for record in registry.records()
        if record.path == path
    ):
        return True
    for other in registry.data_dir.glob("registry-migration*.json"):
        journal = _load_journal(other) if other != journal_path else None
        if journal is None:
            continue
        for step in _step_by_name(journal):
            if step["state"] == "rolled_back" or Path(step["target"]) != target:
                continue
            # Its run stopped before the link: is the shared copy its only full one?
            source = Path(step["source"])
            verify = _check_verify(journal.get("verify", "structural"))
            if (
                not source.is_dir()
                or fingerprint_collection(source, verify) != step["fingerprint"]
            ):
                return True
    return False


def _misnamed_records(
    registry: CollectionRegistry, targets: list[Path]
) -> list[CollectionRecord]:
    """Records to correct before ``targets`` can be registered.

    An older release registered a renamed collection under its old name, which
    then blocks the collection that has this name.
    """
    names = {target.name for target in targets}
    paths = {_relative_collection_path(target.parent, target) for target in targets}
    records = registry.records()
    misnamed = [
        record
        for record in records
        if record.name != Path(record.path).name
        and (record.path in paths or record.name in names)
    ]
    taken = {record.name for record in records if record not in misnamed}
    for record in misnamed:
        directory = registry.data_dir / record.path
        if directory.name in taken or not (record.path in paths or directory.is_dir()):
            raise MigrationError(
                f"The registry gives the name '{record.name}' to '{directory}' (id "
                f"{record.id}), and it cannot be corrected: that directory is missing "
                f"or the name '{directory.name}' is taken. Restore the directory, or "
                f"remove this entry from '{registry.path}', then re-run."
            )
    return misnamed


def _not_added_messages(root: Path, steps: list[dict]) -> list[str]:
    """One line per collection whose id this migration left out of the file."""
    path = root / SELECTION_FILENAME
    entries = load_definition(path).entries if path.is_file() else ()
    messages = []
    for step in steps:
        if step.get("added", True):
            continue
        name = _shared_name(step)
        listed = "that name" if name in entries else "its id"
        messages.append(f"'{name}': id not added, '{path}' already lists {listed}.")
    return messages


def migrate(
    workspace: Path,
    *,
    dry_run: bool = False,
    on_collision: str = "abort",
    registry: Optional[CollectionRegistry] = None,
    verify: Optional[str] = None,
) -> MigrationReport:
    """Move this workspace's local collections into the shared global store.

    A dry run performs zero writes and reports collisions. A real run journals
    every step first, so interrupting it and re-running resumes; running it
    again after it completed is a no-op. Each migrated collection is added to
    the committed ``indexed.toml`` at the Git worktree root — that definition,
    not a workspace pointer, is what tells this repository what it selects.
    ``verify`` picks the fingerprint mode (default ``structural``); a resumed
    run keeps the mode its journal began with, since the journaled fingerprints
    are only comparable to that mode.
    """
    workspace = Path(workspace)
    registry = registry or CollectionRegistry()
    definition_root = _definition_root(workspace)
    _check_definition(definition_root)
    pointers = WorkspacePointers(workspace)
    workspace_key = pointers.workspace_key()

    journal_path = registry.journal_path_for(workspace_key)
    existing = _load_journal(journal_path)
    if existing is not None:
        _refuse_unfinished_rollback(existing)
    resuming = existing is not None and not dry_run
    if verify is not None:
        _check_verify(verify)
    if resuming:
        assert existing is not None
        journaled = _check_verify(existing.get("verify", "structural"))
        pending = any(s["state"] != "linked" for s in _step_by_name(existing))
        if verify is not None and verify != journaled and pending:
            raise MigrationError(
                f"This migration was started with --verify={journaled}; resume it "
                f"with --verify={journaled} (or omit the flag), or --rollback."
            )
        verify = journaled
    verify = verify or "structural"

    # A resumed run is driven by its journal, so the plan only supplies the report
    # skeleton; skip the hashing it would otherwise repeat over every tree.
    report = plan(
        workspace,
        on_collision=on_collision,
        registry=registry,
        verify="structural" if resuming else verify,
    )
    report = replace(report, verify=verify)

    if dry_run:
        if existing is not None:
            # A dry run during an unfinished migration reports the journal's
            # steps (the disk no longer describes them) but still writes nothing.
            report = _journal_report(report, existing, action="plan")
        misnamed = _misnamed_records(
            registry, [Path(item.target) for item in report.collections]
        )
        report = replace(
            report,
            messages=tuple(
                f"'{record.name}': the registry entry of '{record.path}' would be "
                f"renamed to '{Path(record.path).name}'."
                for record in misnamed
            ),
        )
        return replace(report, action="plan", dry_run=True)

    if existing is not None:
        return _resume(
            report,
            existing,
            journal_path=journal_path,
            registry=registry,
            workspace_key=workspace_key,
            global_collections=Path(report.global_collections),
            definition_root=definition_root,
        )

    if not report.collections:
        return replace(report, action="noop", dry_run=False)

    if report.collisions:
        raise MigrationError(
            "; ".join(
                f"'{item.name}': {item.collision}"
                for item in report.collections
                if item.action == "conflict"
            )
            + ". Re-run with --on-collision adopt (identical copy) or rename."
        )

    journal = {
        "version": REGISTRY_VERSION,
        "workspace": workspace_key,
        "verify": verify,
        "definition": str(definition_root),
        "started_at": utc_now(),
        "completed_at": None,
        "steps": [
            {
                "name": item.name,
                "engine": item.engine,
                "source": item.source,
                "target": item.target,
                "action": item.action,
                "fingerprint": item.fingerprint,
                "id": None,
                "state": "planned",
            }
            for item in report.collections
        ],
    }
    return _run_steps(
        journal,
        journal_path=journal_path,
        registry=registry,
        workspace_key=workspace_key,
        global_collections=Path(report.global_collections),
        report=report,
        definition_root=definition_root,
    )


def _refuse_unfinished_rollback(journal: dict) -> None:
    for step in _step_by_name(journal):
        if step["state"] == "rolled_back":
            raise MigrationError(
                "A rollback is in progress. Resume it with --rollback."
            )
        source = Path(step["source"])
        partial = _partial_copy(source)
        if step["state"] == "linked" and partial.is_dir():
            raise MigrationError(
                f"A rollback of '{step['name']}' was interrupted: '{partial}' is "
                "incomplete. Finish it: resume it with --rollback."
            )
        if step["state"] != "linked" or not source.is_dir():
            continue
        if not Path(step["target"]).is_dir():
            raise MigrationError(
                f"'{step['name']}' was migrated, but '{source}' exists and the shared "
                "copy is gone. Run --rollback, which keeps the local collection. If a "
                "rollback was interrupted, resume it with --rollback too."
            )
        raise MigrationError(
            f"'{step['name']}' was migrated, but '{source}' exists. If a rollback "
            "was interrupted, resume it with --rollback. If this is a new "
            "collection, move it away, run --rollback, put it back in place of the "
            "restored copy, then run migrate."
        )


def _journal_report(
    report: MigrationReport,
    journal: dict,
    *,
    action: str,
    resumed: bool = False,
) -> MigrationReport:
    """Report the journal's steps — the only truth once a run has started.

    A resumed run cannot re-derive the plan from disk (already-moved sources are
    gone), so the journal is authoritative for name/target/action.
    """
    plans = tuple(
        CollectionPlan(
            name=step["name"],
            engine=step["engine"],
            source=step["source"],
            target=step["target"],
            size_bytes=_tree_size(Path(step["source"])),
            fingerprint=step["fingerprint"],
            action=step["action"],
            collision=(
                f"renamed to '{_shared_name(step)}'"
                if _shared_name(step) != step["name"]
                else None
            ),
        )
        for step in _step_by_name(journal)
    )
    return replace(
        report,
        collections=plans,
        action=action,
        resumed=resumed,
        affected_bytes=sum(item.size_bytes for item in plans),
    )


def _resume(
    report: MigrationReport,
    journal: dict,
    *,
    journal_path: Path,
    registry: CollectionRegistry,
    workspace_key: str,
    global_collections: Path,
    definition_root: Path,
) -> MigrationReport:
    """Continue an interrupted run from its journal (no re-planning)."""
    report = _journal_report(report, journal, action="migrate", resumed=True)
    return _run_steps(
        journal,
        journal_path=journal_path,
        registry=registry,
        workspace_key=workspace_key,
        global_collections=global_collections,
        report=report,
        definition_root=definition_root,
        resumed=True,
    )


@contextmanager
def _relocation_guard(steps: list[dict]) -> Generator[None]:
    from indexed.core.collection_guard import (
        assert_no_migration_artifacts,
        collection_guard,
        same_filesystem_entry,
    )
    from indexed.core.errors import CoreV2Error

    pairs = [(Path(step["source"]), Path(step["target"])) for step in steps]

    def check_paths() -> None:
        for source, target in pairs:
            _require_distinct_stores(source.parent, target.parent)
            if same_filesystem_entry(source, target):
                raise MigrationError(
                    f"Storage relocation paths '{source}' and '{target}' name the same collection."
                )

    check_paths()
    paths = [path for pair in pairs for path in pair]
    try:
        with collection_guard(*paths):
            check_paths()
            for path in paths:
                assert_no_migration_artifacts(path, include_backup=True)
            yield
    except CoreV2Error as exc:
        raise MigrationError(str(exc)) from exc


def _run_steps(
    journal: dict,
    *,
    journal_path: Path,
    registry: CollectionRegistry,
    workspace_key: str,
    global_collections: Path,
    report: MigrationReport,
    definition_root: Path,
    resumed: bool = False,
) -> MigrationReport:
    """Drive every journal step to ``linked``, reconciling from disk each time."""
    verify = _check_verify(journal.get("verify", "structural"))
    steps = _step_by_name(journal)
    pending = [step for step in steps if step["state"] != "linked"]
    targets = [Path(step["target"]) for step in steps]
    if (
        not pending
        and journal.get("completed_at")
        and not _misnamed_records(registry, targets)
    ):
        return replace(report, action="migrate", dry_run=False, resumed=resumed)

    with _relocation_guard(pending or steps):
        if _load_journal(journal_path) != (journal if resumed else None):
            raise MigrationError("The relocation journal changed. Retry the command.")
        for record in _misnamed_records(registry, targets):
            registry.add(
                name=Path(record.path).name,
                engine=record.engine,
                path=record.path,
                workspace=record.workspace,
                record_id=record.id,
            )
        # Journaled before anything is written, so a rollback knows every id.
        for step in pending:
            if step["id"] is None:
                _claim_id(step, registry, definition_root, workspace_key)
        _save_journal(journal_path, journal)
        for step in pending:
            _reconcile(
                step,
                action=step["action"],
                fingerprint=step["fingerprint"],
                verify=verify,
                save=lambda: _save_journal(journal_path, journal),
            )
            _save_journal(journal_path, journal)

            if step["state"] == "planned":
                _move_dir(Path(step["source"]), Path(step["target"]))
                step["state"] = "moved"
                _save_journal(journal_path, journal)

            if verify == "hash" and step["action"] == "move":
                _verify_moved(step)

            record = registry.add(
                name=_shared_name(step),
                engine=step["engine"],
                path=_relative_collection_path(
                    global_collections, Path(step["target"])
                ),
                workspace=workspace_key,
                fingerprint=step["fingerprint"],
                record_id=step["id"],
            )
            # An older journal has an id but no `added`; that id may be its own work.
            unknown = not step.keys() & {"added", "new_id"}
            if record.id != step["id"]:  # another workspace registered it first
                step.update(id=record.id, new_id=False, action="adopt")
            step["state"] = "registered"
            # Saved before the write and never unset: a resumed run finds its own id listed.
            added = _adds_entry(definition_root, step)
            if added or not unknown:
                step["added"] = added or step.get("added", False)
            _save_journal(journal_path, journal)

            add_collection(definition_root, record.id, name=_shared_name(step))
            registry.link_workspace(record.id, workspace_key)
            _discard_partial_copies(step)
            step["state"] = "linked"
            _save_journal(journal_path, journal)

        journal["completed_at"] = utc_now()
        _save_journal(journal_path, journal)
    return replace(
        report,
        action="migrate",
        dry_run=False,
        resumed=resumed,
        messages=(*report.messages, *_not_added_messages(definition_root, steps)),
    )


# --- rollback ----------------------------------------------------------------


def _plan_restore(step: dict, keep_shared: bool, verify: str) -> str:
    """How to make the local copy complete, without changing anything yet.

    ``keep``: it is complete. ``drop``: it is, and the shared one goes. ``copy``
    or ``move``: it comes from the shared one. Raises if a copy would be lost.
    """
    source, target = Path(step["source"]), Path(step["target"])
    partial = _partial_copy(source)
    refusal = f"Rollback cannot restore '{step['name']}': "

    def unchanged() -> bool:
        return fingerprint_collection(source, verify) == step["fingerprint"]

    # A run killed at `planned` may not have moved anything: is this its data?
    foreign = (
        target.is_dir()
        and step["state"] == "planned"
        and fingerprint_collection(target, verify) != step["fingerprint"]
    )
    if foreign or not target.is_dir():
        # A killed adoption or a killed move across devices can leave the local copy
        # half removed, so beside a foreign shared one it must prove to be complete.
        if (source / "manifest.json").is_file() and (
            unchanged()
            or (foreign and _scan(source, "hash") == _scan(target, "hash"))
            or (not foreign and (step["action"] == "move" or step["state"] == "linked"))
        ):
            if not partial.is_dir():
                return "keep"
            raise MigrationError(
                f"{refusal}'{partial}' is an incomplete copy. If '{source}' is "
                f"complete, delete '{partial}', then re-run."
            )
        if foreign and source.is_dir():
            raise MigrationError(
                f"{refusal}'{source}' is incomplete, or it was changed after the "
                f"migration stopped, and '{target}' is not the recorded copy either. "
                "The shared one may belong to another project, so leave it in place. "
                f"Move '{source}' away, put a copy of '{target}' there, then re-run. "
                "If the one you moved away is complete, put it back in place of that "
                "copy afterwards."
            )
        if foreign:
            raise MigrationError(
                f"{refusal}there is no copy at '{source}', and '{target}' is not the "
                "recorded copy. It may belong to another project, so leave it in "
                f"place. Put your copy at '{source}', then re-run. If '{target}' is "
                "your own collection and was updated since, put a copy of it there."
            )
        raise MigrationError(
            f"{refusal}there is no complete copy at '{source}' or '{target}'. Put a "
            f"complete copy at '{target}', then re-run."
        )
    if source.is_dir():
        if keep_shared and unchanged():
            return "keep"
        local, shared = _scan(source, "hash").items(), _scan(target, "hash").items()
        if shared <= local:
            return "keep" if keep_shared else "drop"
        # What an interrupted copy or removal left behind is part of the shared copy.
        if not local <= shared:
            raise MigrationError(
                f"{refusal}both '{source}' and '{target}' exist and they differ. Move "
                "the local one away, then re-run."
            )
    return "copy" if keep_shared else "move"


def _restore_local(step: dict, how: str) -> None:
    source, target = Path(step["source"]), Path(step["target"])
    if how == "drop":
        shutil.rmtree(target)
    elif how == "copy":
        _copy_dir(target, source)
    elif how == "move":
        if source.is_dir():
            shutil.rmtree(source)
        _move_dir(target, source)


def rollback(
    workspace: Path,
    *,
    registry: Optional[CollectionRegistry] = None,
) -> MigrationReport:
    """Undo this workspace's migration, restoring its local collections.

    A shared directory or record is deleted only if this migration put it there and
    no other workspace uses it. A local copy that exists beside the shared one is
    replaced only after a comparison by content. A copy that cannot be restored
    stops the rollback before the first collection is changed.
    """
    workspace = Path(workspace)
    registry = registry or CollectionRegistry()
    pointers = WorkspacePointers(workspace)
    workspace_key = pointers.workspace_key()
    journal_path = registry.journal_path_for(workspace_key)
    journal = _load_journal(journal_path)
    if journal is None or journal.get("workspace") != workspace_key:
        raise MigrationError(
            "No migration to roll back for this workspace "
            f"(looked for a journal at '{journal_path}')."
        )
    # The journaled fingerprints are comparable to this mode only.
    verify = _check_verify(journal.get("verify", "structural"))

    local_collections = get_collections_path(get_local_root(workspace))
    global_collections = get_collections_path(registry.global_root)
    definition_root = find_git_root(workspace)
    if definition_root is not None:
        _check_definition(definition_root)
    messages: list[str] = []
    plans: list[CollectionPlan] = []

    pending = [
        step
        for step in reversed(_step_by_name(journal))
        if step["state"] != "rolled_back"
    ]
    with _relocation_guard(pending):
        if _load_journal(journal_path) != journal:
            raise MigrationError("The relocation journal changed. Retry the command.")
        restores = []
        for step in pending:
            source = Path(step["source"])
            target = Path(step["target"])
            if step["id"] is None:
                _claim_id(step, registry, definition_root, workspace_key)
            record = _record_at(registry, target, step["id"])
            used_elsewhere = _used_elsewhere(
                registry, journal_path, workspace_key, target
            )
            put_there = step["action"] == "move" and (
                step["state"] != "planned" or not source.is_dir()
            )
            keep_shared = (
                used_elsewhere
                or not put_there
                or (record is not None and record.id != step["id"])
            )
            how = _plan_restore(step, keep_shared, verify)
            restores.append((step, record, used_elsewhere, how))

        for step, record, used_elsewhere, how in restores:
            collection_id = step["id"]
            _restore_local(step, how)
            if how == "copy":
                messages.append(
                    f"{step['name']}: restored from the shared copy, which stays."
                )

            # Keep the existing links if restoring the local copy fails.
            pointers.unlink(step["name"])
            # With `new_id` but no `added`, the run stopped before it touched the file.
            unknown = not step.keys() & {"added", "new_id"}
            created = record is None or _created_record(step, record, workspace_key)
            if definition_root is not None and step.get("added", unknown and created):
                remove_collection(definition_root, collection_id)
            elif unknown:
                messages.append(
                    f"{step['name']}: if '{SELECTION_FILENAME}' lists {collection_id} "
                    "and you did not add it, remove that entry."
                )
            registry.unlink_workspace(collection_id, workspace_key)
            if (
                record is not None
                and record.id == collection_id
                and created
                and not used_elsewhere
            ):
                registry.remove(collection_id)
            _discard_partial_copies(step)

            step["state"] = "rolled_back"
            _save_journal(journal_path, journal)
            plans.append(
                CollectionPlan(
                    name=step["name"],
                    engine=step["engine"],
                    source=step["source"],
                    target=step["target"],
                    size_bytes=_tree_size(Path(step["source"])),
                    fingerprint=step["fingerprint"],
                    action=step["action"],
                )
            )

        journal_path.unlink(missing_ok=True)
    return MigrationReport(
        action="rollback",
        dry_run=False,
        workspace=workspace_key,
        local_collections=str(local_collections),
        global_collections=str(global_collections),
        collections=tuple(plans),
        affected_bytes=sum(item.size_bytes for item in plans),
        messages=tuple(messages),
        verify=None,
    )


def describe_journal(path: Path) -> Optional[dict]:
    """Expose the journal for diagnostics/tests without importing privates."""
    return _load_journal(path)
