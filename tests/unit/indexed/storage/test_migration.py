"""Unit tests for the shared-store migration's planning and collision rules.

Fake collection directories + a stubbed descriptor lookup keep this about the
decision table (move / adopt / conflict / rename) without embedding a model.
The end-to-end behaviour lives in ``tests/system/test_collection_registry.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from indexed.cli.storage.commands import _migration
from indexed.config.collections_registry import (
    CollectionRegistry,
    CollectionRegistryError,
)
from indexed.config.workspace_selection import load_definition, resolve_entries


def _fake_collection(root: Path, name: str, *, body: str = "payload") -> Path:
    """A minimal collection the facade would classify as v1."""
    path = root / name
    path.mkdir(parents=True)
    (path / "manifest.json").write_text(
        json.dumps({"collectionName": name, "indexers": [{"name": "faiss"}]})
    )
    (path / "documents.json").write_text(json.dumps({"body": body}))
    return path


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A workspace whose descriptors are stubbed to the fake manifests on disk."""
    project = tmp_path / "proj"
    (project / ".indexed" / "data" / "collections").mkdir(parents=True)
    # The definition migrate writes belongs at a Git worktree root (#344).
    (project / ".git").mkdir()
    monkeypatch.setattr(
        _migration,
        "_describe_local",
        lambda path: (
            {
                child.name: "1"
                for child in sorted(path.iterdir())
                if (child / "manifest.json").is_file()
            }
            if path.is_dir()
            else {}
        ),
    )
    return project


@pytest.fixture
def registry(tmp_path: Path) -> CollectionRegistry:
    return CollectionRegistry(tmp_path / "global")


def test_plan_reports_collision_kinds_without_writing(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = workspace / ".indexed" / "data" / "collections"
    _fake_collection(local, "same")
    _fake_collection(local, "different")
    shared = registry.global_root / "data" / "collections"
    _fake_collection(shared, "same")
    differing = _fake_collection(shared, "different")
    (differing / "documents.json").write_text(json.dumps({"body": "other"}))

    report = _migration.plan(workspace, registry=registry)

    by_name = {item.name: item for item in report.collections}
    assert by_name["same"].collision is not None
    assert "identical copy" in by_name["same"].collision
    assert by_name["different"].action == "conflict"
    assert "DIFFERENT collection" in by_name["different"].collision
    assert report.collisions == 2
    assert report.affected_bytes > 0
    assert not registry.path.exists()


def test_adopt_policy_marks_identical_copies(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = workspace / ".indexed" / "data" / "collections"
    _fake_collection(local, "docs")
    _fake_collection(registry.global_root / "data" / "collections", "docs")

    report = _migration.plan(workspace, on_collision="adopt", registry=registry)
    assert [item.action for item in report.collections] == ["adopt"]


def test_cli_reports_migration_paths_and_reverse_paths_on_rollback(
    workspace: Path, registry: CollectionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from indexed.cli.storage.commands.migrate import app

    local = _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")
    shared = registry.global_root / "data" / "collections" / "docs"
    monkeypatch.chdir(workspace)
    monkeypatch.setattr(_migration, "CollectionRegistry", lambda: registry)
    runner = CliRunner(env={"COLUMNS": "48"})

    moved = runner.invoke(app, [])

    assert moved.exit_code == 0, moved.stdout
    assert any(
        "Source" in line and str(local) in line for line in moved.stdout.splitlines()
    )
    assert any(
        "Destination" in line and str(shared) in line
        for line in moved.stdout.splitlines()
    )
    assert "Disposition  Move" in moved.stdout
    assert "indexed storage migrate --rollback" in moved.stdout

    restored = runner.invoke(app, ["--rollback"])

    assert restored.exit_code == 0, restored.stdout
    assert any(
        "Source" in line and str(shared) in line
        for line in restored.stdout.splitlines()
    )
    assert any(
        "Destination" in line and str(local) in line
        for line in restored.stdout.splitlines()
    )


def test_rename_policy_targets_a_distinct_name(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = workspace / ".indexed" / "data" / "collections"
    _fake_collection(local, "docs")
    shared = _fake_collection(registry.global_root / "data" / "collections", "docs")
    (shared / "documents.json").write_text(json.dumps({"body": "other"}))

    report = _migration.plan(workspace, on_collision="rename", registry=registry)
    target = report.collections[0].target
    assert report.collections[0].action == "move"
    assert Path(target).name.startswith("docs-")
    assert Path(target).name != "docs"


def test_unknown_collision_policy_is_refused(
    workspace: Path, registry: CollectionRegistry
) -> None:
    with pytest.raises(_migration.MigrationError, match="Unknown collision policy"):
        _migration.plan(workspace, on_collision="merge", registry=registry)


def test_real_migration_refuses_collisions_before_touching_data(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = workspace / ".indexed" / "data" / "collections"
    _fake_collection(local, "docs")
    shared = _fake_collection(registry.global_root / "data" / "collections", "docs")
    (shared / "documents.json").write_text(json.dumps({"body": "other"}))

    with pytest.raises(_migration.MigrationError, match="on-collision"):
        _migration.migrate(workspace, registry=registry)

    # Nothing moved, nothing was registered.
    assert (local / "docs" / "manifest.json").is_file()
    assert not registry.path.exists()


# --- --verify=structural|hash -------------------------------------------------


def _same_shape_pair(
    workspace: Path, registry: CollectionRegistry
) -> tuple[Path, Path]:
    """Local + shared 'docs': identical names and sizes, different bytes."""
    local = _fake_collection(
        workspace / ".indexed" / "data" / "collections", "docs", body="aaaa"
    )
    shared = _fake_collection(
        registry.global_root / "data" / "collections", "docs", body="bbbb"
    )
    for name in ("documents.json", "manifest.json"):
        assert (local / name).stat().st_size == (shared / name).stat().st_size
    assert (local / "documents.json").read_bytes() != (
        shared / "documents.json"
    ).read_bytes()
    return local, shared


def test_structural_relocation_retains_legacy_copies_with_different_bytes(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local, shared = _same_shape_pair(workspace, registry)

    report = _migration.plan(
        workspace, on_collision="adopt", registry=registry, verify="structural"
    )

    assert [item.action for item in report.collections] == ["conflict"]
    with pytest.raises(_migration.MigrationError, match="documents.json"):
        _migration.migrate(
            workspace, on_collision="adopt", registry=registry, verify="structural"
        )
    assert (local / "documents.json").read_text() == '{"body": "aaaa"}'
    assert (shared / "documents.json").read_text() == '{"body": "bbbb"}'
    assert not registry.path.exists()


def test_hash_verify_refuses_same_size_collections_and_names_the_file(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local, shared = _same_shape_pair(workspace, registry)

    report = _migration.plan(workspace, registry=registry, verify="hash")
    assert [item.action for item in report.collections] == ["conflict"]
    assert "documents.json" in (report.collections[0].collision or "")

    with pytest.raises(_migration.MigrationError, match="documents.json"):
        _migration.migrate(workspace, registry=registry, verify="hash")
    assert (local / "documents.json").is_file()
    assert not registry.path.exists()


def test_adopt_with_hash_never_deletes_a_mismatching_local_copy(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local, shared = _same_shape_pair(workspace, registry)

    with pytest.raises(_migration.MigrationError, match="documents.json"):
        _migration.migrate(
            workspace, on_collision="adopt", registry=registry, verify="hash"
        )

    assert (local / "documents.json").read_text() == '{"body": "aaaa"}'
    assert (shared / "documents.json").read_text() == '{"body": "bbbb"}'


def test_adopt_reconcile_with_hash_keeps_a_source_that_drifted(
    tmp_path: Path,
) -> None:
    """Resume path: the journaled print matches the target but not the source."""
    source = _fake_collection(tmp_path / "local", "docs", body="aaaa")
    target = _fake_collection(tmp_path / "shared", "docs", body="bbbb")
    step = {
        "name": "docs",
        "source": str(source),
        "target": str(target),
        "state": "planned",
    }
    journaled = _migration.fingerprint_collection(target, "hash")

    with pytest.raises(_migration.MigrationError, match="differ"):
        _migration._reconcile(
            step, action="adopt", fingerprint=journaled, verify="hash"
        )

    assert source.is_dir()


@pytest.mark.parametrize(
    ("verify", "justification"),
    [("structural", "content hash"), ("hash", "content hash")],
)
def test_adopting_an_identical_copy_logs_which_check_justified_the_delete(
    workspace: Path,
    registry: CollectionRegistry,
    caplog: pytest.LogCaptureFixture,
    verify: str,
    justification: str,
) -> None:
    local = _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")
    _fake_collection(registry.global_root / "data" / "collections", "docs")

    with caplog.at_level("INFO", logger=_migration.logger.name):
        _migration.migrate(
            workspace, on_collision="adopt", registry=registry, verify=verify
        )

    assert not local.exists()
    lines = [
        r.getMessage() for r in caplog.records if "Removed local" in r.getMessage()
    ]
    assert len(lines) == 1
    assert justification in lines[0]
    # Under workspace selection (#372) the migrated collection is selected by
    # the committed definition, not by the deprecated local pointer.
    definition = workspace / "indexed.toml"
    assert definition.is_file()
    record = registry.find("docs")
    assert record is not None
    assert record.id in definition.read_text(encoding="utf-8")


def test_hash_verify_checks_the_moved_bytes_against_the_planned_content(
    workspace: Path, registry: CollectionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")
    real_move = _migration._move_dir

    def corrupting_move(source: Path, target: Path) -> None:
        real_move(source, target)
        (target / "documents.json").write_text(json.dumps({"body": "garbage"[:7]}))

    monkeypatch.setattr(_migration, "_move_dir", corrupting_move)
    # "payload" and "garbage" are both 7 bytes: only a content check sees it.
    with pytest.raises(_migration.MigrationError, match="documents.json|content"):
        _migration.migrate(workspace, registry=registry, verify="hash")
    assert not registry.path.exists()


def test_structural_verify_misses_the_same_corruption(
    workspace: Path, registry: CollectionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")
    real_move = _migration._move_dir

    def corrupting_move(source: Path, target: Path) -> None:
        real_move(source, target)
        (target / "documents.json").write_text(json.dumps({"body": "garbage"[:7]}))

    monkeypatch.setattr(_migration, "_move_dir", corrupting_move)
    report = _migration.migrate(workspace, registry=registry)
    assert report.action == "migrate"


def test_unknown_verify_mode_is_refused(
    workspace: Path, registry: CollectionRegistry
) -> None:
    with pytest.raises(_migration.MigrationError, match="Unknown verify mode"):
        _migration.plan(workspace, registry=registry, verify="md5")


def test_relocation_refuses_same_resolved_store(workspace: Path) -> None:
    registry = CollectionRegistry(global_root=workspace / ".indexed")
    local = _fake_collection(registry.global_root / "data" / "collections", "docs")
    before = (local / "documents.json").read_bytes()

    with pytest.raises(_migration.MigrationError, match="non-overlapping stores"):
        _migration.migrate(workspace, registry=registry, on_collision="adopt")

    assert (local / "documents.json").read_bytes() == before
    assert not registry.path.exists()
    assert not (workspace / "indexed.toml").exists()


def test_relocation_refuses_case_aliased_stores(workspace: Path) -> None:
    alias = workspace.with_name(workspace.name.upper())
    if not alias.is_dir() or not alias.samefile(workspace):
        pytest.skip("Filesystem preserves distinct case aliases")
    registry = CollectionRegistry(global_root=alias / ".indexed")
    local = _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")
    before = (local / "documents.json").read_bytes()

    with pytest.raises(_migration.MigrationError, match="non-overlapping stores"):
        _migration.migrate(workspace, registry=registry, on_collision="adopt")
    with pytest.raises(_migration.MigrationError, match="non-overlapping stores"):
        _migration._require_distinct_stores(
            local.parent, registry.global_root / "data" / "collections" / "future"
        )

    assert (local / "documents.json").read_bytes() == before
    assert not registry.path.exists()
    assert not (workspace / "indexed.toml").exists()


def test_relocation_preview_does_not_recover_stranded_store(
    tmp_path: Path,
) -> None:
    from tests.unit.indexed.core.test_recovery import dead_pid, make_generation

    workspace = tmp_path / "workspace"
    (workspace / ".git").mkdir(parents=True)
    registry = CollectionRegistry(global_root=tmp_path / "global")
    local = workspace / ".indexed" / "data" / "collections"
    pid = dead_pid()
    trash = local / f"docs.trash-{pid}"
    staging = local / f"docs.tmp-{pid}-abcdef12"
    make_generation(trash, payload="old")
    make_generation(staging, payload="new")

    with pytest.raises(_migration.MigrationError, match="Cannot classify"):
        _migration.migrate(workspace, registry=registry, dry_run=True)

    assert (trash / "payload.txt").read_text() == "old"
    assert (staging / "payload.txt").read_text() == "new"
    assert not (local / "docs").exists()
    assert not registry.path.exists()


def test_completed_relocation_rerun_does_not_rewrite_journal(
    workspace: Path,
    registry: CollectionRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")
    _migration.migrate(workspace, registry=registry)

    def forbidden_write(*args):
        pytest.fail("A completed relocation rewrote its journal")

    monkeypatch.setattr(_migration, "_save_journal", forbidden_write)
    assert _migration.migrate(workspace, registry=registry).resumed


def test_resume_cannot_switch_verify_mode(
    workspace: Path, registry: CollectionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")

    def boom(source: Path, target: Path) -> None:
        raise OSError("killed")

    monkeypatch.setattr(_migration, "_move_dir", boom)
    with pytest.raises(OSError):
        _migration.migrate(workspace, registry=registry, verify="hash")
    monkeypatch.undo()

    with pytest.raises(_migration.MigrationError, match="--verify=hash"):
        _migration.migrate(workspace, registry=registry, verify="structural")
    # no flag -> the journal's mode is used, and the run completes
    assert _migration.migrate(workspace, registry=registry).resumed


def test_hashing_reads_in_bounded_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "blob.bin"
    path.write_bytes(b"x" * 10_000)
    monkeypatch.setattr(_migration, "HASH_CHUNK_BYTES", 1024)
    reads: list[int] = []
    real_open = Path.open

    def spying_open(self: Path, *args, **kwargs):
        handle = real_open(self, *args, **kwargs)
        if self != path:
            return handle

        class Spy:
            def __enter__(self_inner):
                handle.__enter__()
                return self_inner

            def __exit__(self_inner, *exc):
                return handle.__exit__(*exc)

            def read(self_inner, size: int = -1):
                reads.append(size)
                return handle.read(size)

        return Spy()

    monkeypatch.setattr(Path, "open", spying_open)
    _migration._hash_file(path)
    assert reads and all(0 < size <= 1024 for size in reads)


def test_hash_verify_peak_memory_stays_bounded_on_a_large_file(
    tmp_path: Path,
) -> None:
    """A whole-file read of 512 MiB would add >=512 MiB of peak RSS."""
    import subprocess
    import sys
    import textwrap

    collection = _fake_collection(tmp_path, "big")
    with (collection / "index.faiss").open("wb") as handle:
        handle.truncate(512 * 1024 * 1024)  # sparse; reads back as zeros
    script = textwrap.dedent(
        f"""
        import resource, sys
        from pathlib import Path
        from indexed.cli.storage.commands import _migration
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        _migration.fingerprint_collection(Path({str(collection)!r}), "hash")
        after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        scale = 1 if sys.platform == "darwin" else 1024
        print((after - before) * scale)
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert int(done.stdout.strip()) < 64 * 1024 * 1024


def test_cli_help_and_validation_state_the_verify_default() -> None:
    import re

    from typer.testing import CliRunner

    from indexed.cli.app import app

    runner = CliRunner()
    helped = runner.invoke(app, ["storage", "migrate", "--help"])
    # Rich wraps every flag in ANSI colour codes when the environment asks for colour
    # (CI does), so the literal "--verify" is not contiguous in the raw output. Strip the
    # escape sequences: the assertion is about the help text, not the renderer.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", helped.output)
    flat = " ".join(plain.split())
    assert "--verify" in flat
    assert "structural (default" in flat
    assert "does NOT compare content" in flat
    assert "No effect with --rollback" in flat

    refused = runner.invoke(app, ["storage", "migrate", "--verify", "md5"])
    assert refused.exit_code == 1
    assert "Unknown verify mode" in " ".join(refused.output.split())


# --- the committed definition (#344) -----------------------------------------


def test_migrate_writes_the_definition_at_the_git_root(
    workspace: Path, registry: CollectionRegistry
) -> None:
    """The selection, not a pointer, is what the repository keeps."""
    _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")

    report = _migration.migrate(workspace, registry=registry)

    assert report.action == "migrate"
    definition = workspace / "indexed.toml"
    assert definition.is_file()
    record = registry.find("docs")
    assert record is not None
    assert record.id in definition.read_text(encoding="utf-8")
    # The pointer is legacy: this run must not create one.
    assert not (workspace / ".indexed" / "collections.json").exists()


def test_migrate_writes_the_definition_above_a_nested_workspace(
    workspace: Path, registry: CollectionRegistry
) -> None:
    """Running from a subdirectory still defines the repository, not the subdir."""
    nested = workspace / "src" / "pkg"
    _fake_collection(nested / ".indexed" / "data" / "collections", "docs")

    _migration.migrate(nested, registry=registry)

    assert (workspace / "indexed.toml").is_file()
    assert not (nested / "indexed.toml").exists()


def test_migrate_refuses_a_directory_outside_git(
    tmp_path: Path, registry: CollectionRegistry
) -> None:
    """A definition must belong to a repository, so this fails with the remedy."""
    project = tmp_path / "plain"
    _fake_collection(project / ".indexed" / "data" / "collections", "docs")

    with pytest.raises(_migration.MigrationError, match="not inside a Git worktree"):
        _migration.migrate(project, registry=registry)


def test_rollback_removes_its_entry_then_deletes_the_definition(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(workspace / ".indexed" / "data" / "collections", "docs")
    _migration.migrate(workspace, registry=registry)
    definition = workspace / "indexed.toml"
    assert definition.is_file()

    _migration.rollback(workspace, registry=registry)

    # The entry was the only one, so the file goes with it.
    assert not definition.exists()


def _local(workspace: Path) -> Path:
    return workspace / ".indexed" / "data" / "collections"


def _shared(registry: CollectionRegistry) -> Path:
    return registry.global_root / "data" / "collections"


def _v1(*entries: str) -> str:
    return f"# ours\nversion = 1\n[collections]\nuse = {json.dumps(entries)}\n"


def _resolved(workspace: Path, registry: CollectionRegistry) -> list[str]:
    """The directories the committed definition selects, in order."""
    path = workspace / "indexed.toml"
    resolved, _ = resolve_entries(
        load_definition(path).entries,
        path=path,
        registry=registry,
        collections_path=_shared(registry),
    )
    return [item.name for item in resolved]


def _crash_in_add(
    workspace: Path, registry: CollectionRegistry, *, written: bool, **options: str
) -> Path:
    """Stop a migration right before or after it writes the definition."""
    real_add = _migration.add_collection

    def crash(*args, **kwargs) -> None:
        if written:
            real_add(*args, **kwargs)
        raise RuntimeError("simulated crash")

    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(_migration, "add_collection", crash)
        with pytest.raises(RuntimeError):
            _migration.migrate(workspace, registry=registry, **options)
    return registry.journal_path_for(str(workspace.resolve()))


def test_a_version_1_file_listing_the_name_is_left_alone(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "docs")
    definition = workspace / "indexed.toml"
    definition.write_text(_v1("docs"))

    report = _migration.migrate(workspace, registry=registry)

    assert definition.read_text() == _v1("docs")
    assert _resolved(workspace, registry) == ["docs"]
    (message,) = report.messages
    assert "'docs'" in message and "already lists that name" in message

    _migration.rollback(workspace, registry=registry)
    assert definition.read_text() == _v1("docs")


def test_version_1_rollback_keeps_an_id_the_user_had_listed(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "docs")
    _fake_collection(_shared(registry), "docs")
    record = registry.add(
        name="docs", engine="1", path="collections/docs", workspace="/other"
    )
    definition = workspace / "indexed.toml"
    definition.write_text(_v1(record.id))

    report = _migration.migrate(workspace, registry=registry, on_collision="adopt")
    (message,) = report.messages
    assert "already lists its id" in message
    _migration.rollback(workspace, registry=registry)

    assert definition.read_text() == _v1(record.id)
    assert registry.by_id(record.id) is not None


@pytest.mark.parametrize("before", [None, _v1("other")])
@pytest.mark.parametrize("written", [False, True])
def test_a_resumed_version_1_run_rolls_back_its_own_id(
    workspace: Path, registry: CollectionRegistry, before: str | None, written: bool
) -> None:
    _fake_collection(_local(workspace), "docs")
    definition = workspace / "indexed.toml"
    if before is not None:
        definition.write_text(before)
    journal = _crash_in_add(workspace, registry, written=written)
    assert json.loads(journal.read_text())["steps"][0]["added"] is True

    report = _migration.migrate(workspace, registry=registry)

    assert report.resumed and report.messages == ()
    _migration.rollback(workspace, registry=registry)
    if before is None:
        assert not definition.exists()
    else:
        assert load_definition(definition).use == ("other",)


def test_a_resumed_journal_without_the_field_still_removes_its_id(
    workspace: Path, registry: CollectionRegistry
) -> None:
    """An older release may have written the id and stopped before `linked`."""
    _fake_collection(_local(workspace), "docs")
    path = _crash_in_add(workspace, registry, written=True)
    journal = json.loads(path.read_text())
    for field in ("added", "new_id"):
        journal["steps"][0].pop(field, None)
    path.write_text(json.dumps(journal))

    _migration.migrate(workspace, registry=registry)
    _migration.rollback(workspace, registry=registry)

    assert not (workspace / "indexed.toml").exists()


# --- --on-collision rename ---------------------------------------------------


def _collision(
    workspace: Path, registry: CollectionRegistry, *, registered: bool = False
) -> str:
    """A local `docs` beside a different shared one; returns the fallback name."""
    _fake_collection(_local(workspace), "docs", body="local")
    _fake_collection(_shared(registry), "docs", body="shared!")
    if registered:
        registry.add(
            name="docs", engine="1", path="collections/docs", workspace="/other"
        )
    plan = _migration.plan(workspace, registry=registry, on_collision="rename")
    return Path(plan.collections[0].target).name


def _body(collection: Path) -> str:
    return json.loads((collection / "documents.json").read_text())["body"]


V2_LISTING = '# ours\nversion = 2\n[collections]\nuse = ["docs"]\n'
V2_DECLARING = '# ours\nversion = 2\n[sources.docs]\ntype = "files"\npath = "."\n'


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("before", [None, _v1("docs"), V2_LISTING, V2_DECLARING])
def test_a_renamed_collection_is_registered_under_its_new_name(
    workspace: Path, registry: CollectionRegistry, before: str | None, registered: bool
) -> None:
    renamed = _collision(workspace, registry, registered=registered)
    definition = workspace / "indexed.toml"
    if before is not None:
        definition.write_text(before)
    records = registry.records()

    report = _migration.migrate(workspace, registry=registry, on_collision="rename")

    record = registry.find(renamed)
    assert record is not None and record.path == f"collections/{renamed}"
    assert load_definition(definition).use[-1] == record.id
    kept = [] if before is None else ["docs"]
    assert _resolved(workspace, registry) == [*kept, renamed]
    assert _body(_shared(registry) / renamed) == "local"
    assert _body(_shared(registry) / "docs") == "shared!"
    assert f"renamed to '{renamed}'" in (report.collections[0].collision or "")
    assert report.messages == ()

    _migration.rollback(workspace, registry=registry)

    assert registry.records() == records
    assert _body(_local(workspace) / "docs") == "local"
    assert _body(_shared(registry) / "docs") == "shared!"
    assert not (_shared(registry) / renamed).exists()
    if before is None:
        assert not definition.exists()
    else:
        assert load_definition(definition).entries == ("docs",)
        if before in (V2_LISTING, V2_DECLARING):
            assert definition.read_text().rstrip() == before.rstrip()


@pytest.mark.parametrize("written", [False, True])
def test_an_interrupted_rename_resumes_and_rolls_back(
    workspace: Path, registry: CollectionRegistry, written: bool
) -> None:
    renamed = _collision(workspace, registry, registered=True)
    (workspace / "indexed.toml").write_text(_v1("docs"))
    _crash_in_add(workspace, registry, written=written, on_collision="rename")

    report = _migration.migrate(workspace, registry=registry)

    assert f"renamed to '{renamed}'" in (report.collections[0].collision or "")
    assert sorted(item.name for item in registry.records()) == ["docs", renamed]
    assert _resolved(workspace, registry) == ["docs", renamed]

    _migration.rollback(workspace, registry=registry)
    assert [item.name for item in registry.records()] == ["docs"]
    assert load_definition(workspace / "indexed.toml").use == ("docs",)


@pytest.mark.parametrize("state", ["moved", "registered", "linked", "completed"])
def test_an_older_rename_journal_corrects_its_record(
    workspace: Path, registry: CollectionRegistry, state: str
) -> None:
    """Before this rule the record was named `docs`, so its id opened the other one."""
    renamed = _collision(workspace, registry)
    definition = workspace / "indexed.toml"
    _migration.migrate(workspace, registry=registry, on_collision="rename")
    path = registry.journal_path_for(str(workspace.resolve()))
    raw = json.loads(registry.path.read_text())
    raw["collections"][0]["name"] = "docs"
    registry.path.write_text(json.dumps(raw))
    record_id = raw["collections"][0]["id"]
    journal = json.loads(path.read_text())
    (step,) = journal["steps"]
    del step["added"]
    step.pop("new_id", None)
    step["state"] = "linked" if state == "completed" else state
    if state != "completed":
        journal["completed_at"] = None
    if state == "moved":  # stopped between the registry and the journal
        step["id"] = None
        definition.unlink()
    path.write_text(json.dumps(journal))

    _migration.migrate(workspace, registry=registry)

    assert [(item.id, item.name) for item in registry.records()] == [
        (record_id, renamed)
    ]
    assert _resolved(workspace, registry) == [renamed]

    _migration.rollback(workspace, registry=registry)
    assert registry.records() == []
    assert not definition.exists()
    assert _body(_local(workspace) / "docs") == "local"


def test_an_older_rename_that_failed_to_register_resumes(
    workspace: Path, registry: CollectionRegistry
) -> None:
    """With `docs` registered, an older release stopped after moving the data."""
    renamed = _collision(workspace, registry, registered=True)
    path = _crash_in_add(workspace, registry, written=False, on_collision="rename")
    journal = json.loads(path.read_text())
    (step,) = journal["steps"]
    registry.remove(step["id"])
    step.update(id=None, state="moved")
    del step["added"]
    step.pop("new_id", None)
    path.write_text(json.dumps(journal))

    _migration.migrate(workspace, registry=registry)

    assert _resolved(workspace, registry) == [renamed]
    _migration.rollback(workspace, registry=registry)
    assert [item.name for item in registry.records()] == ["docs"]
    assert not (workspace / "indexed.toml").exists()


# --- killed between the registry and the journal ------------------------------


def _crash_after_registering(
    workspace: Path, registry: CollectionRegistry, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Stop right after the registry write; returns the id it wrote."""
    real_add = registry.add
    ids: list[str] = []

    def crash(**kwargs):
        ids.append(real_add(**kwargs).id)
        raise RuntimeError("simulated kill")

    with monkeypatch.context() as fault:
        fault.setattr(registry, "add", crash)
        with pytest.raises(RuntimeError):
            _migration.migrate(workspace, registry=registry, on_collision="rename")
    return ids[0]


@pytest.mark.parametrize("renames", [False, True])
def test_rollback_after_a_kill_leaves_no_orphan_record(
    workspace: Path,
    registry: CollectionRegistry,
    monkeypatch: pytest.MonkeyPatch,
    renames: bool,
) -> None:
    if renames:
        _collision(workspace, registry, registered=True)
    else:
        _fake_collection(_local(workspace), "docs", body="local")
    records = registry.records()
    record_id = _crash_after_registering(workspace, registry, monkeypatch)
    assert registry.by_id(record_id) is not None

    _migration.rollback(workspace, registry=registry)

    assert registry.records() == records
    assert _body(_local(workspace) / "docs") == "local"
    assert not (workspace / "indexed.toml").exists()


def test_a_run_resumed_after_a_kill_keeps_its_id(
    workspace: Path, registry: CollectionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_collection(_local(workspace), "docs")
    record_id = _crash_after_registering(workspace, registry, monkeypatch)

    _migration.migrate(workspace, registry=registry)

    assert [item.id for item in registry.records()] == [record_id]
    assert load_definition(workspace / "indexed.toml").use == (record_id,)
    _migration.rollback(workspace, registry=registry)
    assert registry.records() == []


@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("stop", ["registry", "definition"])
def test_rollback_keeps_a_record_from_before_the_migration(
    workspace: Path,
    registry: CollectionRegistry,
    monkeypatch: pytest.MonkeyPatch,
    listed: bool,
    resume: bool,
    stop: str,
) -> None:
    """`index remove` leaves the record behind, so it can predate the data."""
    record = registry.add(
        name="docs", engine="1", path="collections/docs", workspace="/other"
    )
    _fake_collection(_local(workspace), "docs")
    before = _v1(record.id) if listed else _v1("other")
    definition = workspace / "indexed.toml"
    definition.write_text(before)

    if stop == "registry":
        _crash_after_registering(workspace, registry, monkeypatch)
    else:
        _crash_in_add(workspace, registry, written=True)
    if resume:
        _migration.migrate(workspace, registry=registry)
    _migration.rollback(workspace, registry=registry)

    assert registry.records() == [record]
    assert load_definition(definition).use == ((record.id,) if listed else ("other",))


def test_an_unreadable_registry_stops_before_anything_moves(
    workspace: Path, registry: CollectionRegistry
) -> None:
    source = _fake_collection(_local(workspace), "docs")
    registry.path.parent.mkdir(parents=True, exist_ok=True)
    registry.path.write_text("{not json")

    with pytest.raises(CollectionRegistryError):
        _migration.migrate(workspace, registry=registry)

    assert source.is_dir()
    assert not registry.journal_path_for(str(workspace.resolve())).exists()


# --- what rollback may delete ------------------------------------------------


class _Killed(BaseException):
    """Stands in for the process dying: no `except Exception` may see it."""


def _files(path: Path) -> dict[str, str]:
    return {
        str(item.relative_to(path)): item.read_text()
        for item in sorted(path.rglob("*"))
        if item.is_file()
    }


def _repository(path: Path, *, body: str = "payload") -> Path:
    (path / ".git").mkdir(parents=True)
    _fake_collection(_local(path), "docs", body=body)
    return path


def _killed_at_planned(workspace: Path, registry: CollectionRegistry) -> Path:
    """Stop right before the data moves."""

    def kill(source: Path, target: Path) -> None:
        raise _Killed

    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(_migration, "_move_dir", kill)
        with pytest.raises(_Killed):
            _migration.migrate(workspace, registry=registry)
    return registry.journal_path_for(str(workspace.resolve()))


def _killed_copy(source: Path, target: Path) -> None:
    Path(target).mkdir(parents=True)
    (Path(target) / "manifest.json").write_text("{")
    raise _Killed


def _killed_removal(path: Path) -> None:
    (Path(path) / "documents.json").unlink()
    raise _Killed


def _killed_rollback(workspace: Path, registry: CollectionRegistry) -> None:
    """Stop after the data is back and before the journal says so."""

    def kill(self: object, name: str) -> None:
        raise _Killed

    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(_migration.WorkspacePointers, "unlink", kill)
        with pytest.raises(_Killed):
            _migration.rollback(workspace, registry=registry)


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("state", ["planned", "moved", "registered", "linked"])
def test_an_older_journal_keeps_a_record_from_before_it(
    workspace: Path, registry: CollectionRegistry, state: str, resume: bool
) -> None:
    _fake_collection(_local(workspace), "docs")
    known = registry.add(
        name="docs", engine="1", path="collections/docs", workspace="/other"
    )
    definition = workspace / "indexed.toml"
    definition.write_text(_v1(known.id))
    if state == "planned":
        path = _killed_at_planned(workspace, registry)
    else:
        _migration.migrate(workspace, registry=registry)
        path = registry.journal_path_for(str(workspace.resolve()))
    journal = json.loads(path.read_text())
    step = journal["steps"][0]
    step.pop("new_id")
    step.pop("added", None)
    step["state"] = state
    if state in ("planned", "moved"):
        step["id"] = None
    if state != "linked":
        journal["completed_at"] = None
        registry.unlink_workspace(known.id, str(workspace.resolve()))
    path.write_text(json.dumps(journal))

    if resume:
        _migration.migrate(workspace, registry=registry)
    _migration.rollback(workspace, registry=registry)

    assert registry.records() == [known]
    assert load_definition(definition).use == (known.id,)
    assert _body(_local(workspace) / "docs") == "payload"


@pytest.mark.parametrize("resume", [False, True])
def test_rollback_keeps_what_another_workspace_migrated_meanwhile(
    workspace: Path, registry: CollectionRegistry, tmp_path: Path, resume: bool
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    before = _files(local)
    _killed_at_planned(workspace, registry)
    other = _repository(tmp_path / "other")
    _migration.migrate(other, registry=registry)
    records = registry.records()

    if resume:
        _migration.migrate(workspace, registry=registry)
        assert _resolved(workspace, registry) == ["docs"]
    _migration.rollback(workspace, registry=registry)

    assert registry.records() == records
    assert _files(_shared(registry) / "docs") == before
    assert _files(local) == before
    assert _resolved(other, registry) == ["docs"]


def test_rollback_keeps_a_shared_copy_another_workspace_adopted(
    workspace: Path, registry: CollectionRegistry, tmp_path: Path
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    before = _files(local)
    _migration.migrate(workspace, registry=registry)
    other = _repository(tmp_path / "other")
    _migration.migrate(other, registry=registry, on_collision="adopt")

    report = _migration.rollback(workspace, registry=registry)

    assert _files(local) == before
    assert _files(_shared(registry) / "docs") == before
    assert _resolved(other, registry) == ["docs"]
    assert "shared copy, which stays" in report.messages[0]


def _misnamed_by_an_older_release(registry: CollectionRegistry) -> Path:
    directory = _fake_collection(_shared(registry), "docs-12345678", body="older")
    registry.add(
        name="docs",
        engine="1",
        path="collections/docs-12345678",
        workspace="/older",
    )
    return directory


def test_a_misnamed_record_is_corrected_before_anything_moves(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "docs")
    _misnamed_by_an_older_release(registry)
    registered = registry.path.read_bytes()

    preview = _migration.migrate(workspace, registry=registry, dry_run=True)

    assert "would be renamed to 'docs-12345678'" in preview.messages[0]
    assert registry.path.read_bytes() == registered

    _migration.migrate(workspace, registry=registry)

    assert {record.name: record.path for record in registry.records()} == {
        "docs-12345678": "collections/docs-12345678",
        "docs": "collections/docs",
    }


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_misnamed_record_without_its_directory_stops_before_anything_moves(
    workspace: Path, registry: CollectionRegistry, dry_run: bool
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    directory = _misnamed_by_an_older_release(registry)
    directory.rename(directory.with_name("elsewhere"))

    with pytest.raises(_migration.MigrationError, match="remove this entry"):
        _migration.migrate(workspace, registry=registry, dry_run=dry_run)

    assert local.is_dir()
    assert not registry.journal_path_for(str(workspace.resolve())).exists()


def test_a_rollback_killed_while_copying_is_completed_by_the_next(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    before = _files(local)
    _fake_collection(_shared(registry), "docs")
    _migration.migrate(workspace, registry=registry, on_collision="adopt")

    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(_migration.shutil, "copytree", _killed_copy)
        with pytest.raises(_Killed):
            _migration.rollback(workspace, registry=registry)
    with pytest.raises(_migration.MigrationError, match="resume it with --rollback"):
        _migration.migrate(workspace, registry=registry)
    _migration.rollback(workspace, registry=registry)

    assert _files(local) == before
    assert not list(_local(workspace).glob("*.tmp-*"))


@pytest.mark.parametrize("resume", [False, True])
def test_an_adoption_killed_while_removing_the_local_copy_restores_all_of_it(
    workspace: Path, registry: CollectionRegistry, resume: bool
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    before = _files(local)
    _fake_collection(_shared(registry), "docs")
    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(_migration.shutil, "rmtree", _killed_removal)
        with pytest.raises(_Killed):
            _migration.migrate(workspace, registry=registry, on_collision="adopt")

    if resume:
        _migration.migrate(workspace, registry=registry)
    _migration.rollback(workspace, registry=registry)

    assert _files(local) == before
    assert _files(_shared(registry) / "docs") == before


def test_rollback_refuses_to_replace_a_local_copy_with_content_of_its_own(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "docs")
    _fake_collection(_shared(registry), "docs")
    _migration.migrate(workspace, registry=registry, on_collision="adopt")
    local = _fake_collection(_local(workspace), "docs", body="made since")
    before = _files(local)

    with pytest.raises(_migration.MigrationError, match="they differ"):
        _migration.rollback(workspace, registry=registry)

    assert _files(local) == before
    assert (_shared(registry) / "docs").is_dir()


@pytest.mark.parametrize("linked_elsewhere", [False, True])
def test_rolling_back_an_adoption_removes_only_the_record_it_made(
    workspace: Path, registry: CollectionRegistry, linked_elsewhere: bool
) -> None:
    _fake_collection(_local(workspace), "docs")
    shared = _fake_collection(_shared(registry), "docs")
    _migration.migrate(workspace, registry=registry, on_collision="adopt")
    if linked_elsewhere:
        registry.link_workspace(registry.records()[0].id, "/other")

    _migration.rollback(workspace, registry=registry)

    assert shared.is_dir()
    assert len(registry.records()) == linked_elsewhere


def test_migrate_after_a_killed_rollback_asks_to_resume_it(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    _migration.migrate(workspace, registry=registry)
    _killed_rollback(workspace, registry)
    assert local.is_dir()

    with pytest.raises(_migration.MigrationError, match="resume it with --rollback"):
        _migration.migrate(workspace, registry=registry)
    _migration.rollback(workspace, registry=registry)

    assert local.is_dir()
    assert registry.records() == []
    assert not (workspace / "indexed.toml").exists()


def test_a_copy_across_devices_is_never_seen_half_written(tmp_path: Path) -> None:
    source = _fake_collection(tmp_path, "docs")
    target = tmp_path / "shared" / "docs"
    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(_migration.shutil, "copytree", _killed_copy)
        with pytest.raises(_Killed):
            _migration._copy_dir(source, target)
    assert not target.exists()

    _migration._copy_dir(source, target)

    assert _files(target) == _files(source)
    assert [item.name for item in target.parent.iterdir()] == ["docs"]


def _adopted_without_a_shared_copy(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "docs")
    shared = _fake_collection(_shared(registry), "docs")
    _migration.migrate(workspace, registry=registry, on_collision="adopt")
    _migration.shutil.rmtree(shared)


def test_a_new_local_collection_stands_in_for_a_removed_shared_one(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _adopted_without_a_shared_copy(workspace, registry)
    local = _fake_collection(_local(workspace), "docs", body="made since")

    _migration.rollback(workspace, registry=registry)

    assert _body(local) == "made since"
    assert registry.records() == []
    assert not (workspace / "indexed.toml").exists()


@pytest.mark.parametrize("leftover", ["none", "partial", "no manifest"])
def test_without_a_complete_copy_rollback_names_a_remedy_that_works(
    workspace: Path, registry: CollectionRegistry, leftover: str
) -> None:
    _adopted_without_a_shared_copy(workspace, registry)
    local = _local(workspace) / "docs"
    if leftover == "partial":
        _fake_collection(_local(workspace), "docs.tmp-0-relocation")
    elif leftover == "no manifest":
        _fake_collection(_local(workspace), "docs")
        (local / "manifest.json").unlink()

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.rollback(workspace, registry=registry)

    target = _shared(registry) / "docs"
    assert f"Put a complete copy at '{target}'" in str(refused.value)
    _fake_collection(target.parent, "docs")
    _migration.rollback(workspace, registry=registry)
    assert _body(local) == "payload"


def test_a_partial_copy_beside_a_complete_one_is_named(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _adopted_without_a_shared_copy(workspace, registry)
    _fake_collection(_local(workspace), "docs", body="made since")
    partial = _fake_collection(_local(workspace), "docs.tmp-0-relocation")

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.rollback(workspace, registry=registry)

    assert f"delete '{partial}'" in str(refused.value)
    _migration.shutil.rmtree(partial)
    _migration.rollback(workspace, registry=registry)
    assert _body(_local(workspace) / "docs") == "made since"


def test_rollback_does_not_take_a_shared_collection_it_never_moved(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    _killed_at_planned(workspace, registry)
    kept = local.rename(workspace / "kept")
    theirs = _fake_collection(_shared(registry), "docs", body="another project's")

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.rollback(workspace, registry=registry)

    assert "leave it in place" in str(refused.value)
    assert f"Put your copy at '{local}'" in str(refused.value)
    assert _body(theirs) == "another project's"
    assert not local.exists()

    kept.rename(local)
    _migration.rollback(workspace, registry=registry)
    assert _body(local) == "payload"
    assert _body(theirs) == "another project's"


def test_rollback_takes_back_data_moved_right_before_a_kill(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    _killed_at_planned(workspace, registry)
    _shared(registry).mkdir(parents=True, exist_ok=True)
    local.rename(_shared(registry) / "docs")

    _migration.rollback(workspace, registry=registry)

    assert _body(local) == "payload"
    assert not (_shared(registry) / "docs").exists()


def test_a_rollback_that_must_refuse_changes_no_collection(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "aaa")
    _fake_collection(_local(workspace), "zzz")
    _migration.migrate(workspace, registry=registry)
    _fake_collection(_local(workspace), "aaa", body="made since")
    before = _files(workspace), _files(_shared(registry)), registry.records()

    with pytest.raises(_migration.MigrationError, match="'aaa'.*they differ"):
        _migration.rollback(workspace, registry=registry)

    assert (
        _files(workspace),
        _files(_shared(registry)),
        registry.records(),
    ) == before


def test_migrate_over_a_new_local_collection_names_a_way_out(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "docs")
    _migration.migrate(workspace, registry=registry)
    local = _fake_collection(_local(workspace), "docs", body="made since")

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.migrate(workspace, registry=registry)

    message = str(refused.value)
    assert "rollback was interrupted, resume it with --rollback" in message
    assert "new collection, move it away" in message
    # The steps the message names.
    aside = local.rename(workspace / "aside")
    _migration.rollback(workspace, registry=registry)
    _migration.shutil.rmtree(local)
    aside.rename(local)
    _migration.migrate(workspace, registry=registry)
    assert _body(_shared(registry) / "docs") == "made since"


def test_migrate_calls_a_partial_copy_incomplete(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "docs")
    _migration.migrate(workspace, registry=registry)
    partial = _fake_collection(_local(workspace), "docs.tmp-0-relocation")

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.migrate(workspace, registry=registry)

    assert f"'{partial}' is incomplete" in str(refused.value)
    assert "resume it with --rollback" in str(refused.value)


def test_a_rollback_report_names_no_verify_mode(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _fake_collection(_local(workspace), "docs")
    moved = _migration.migrate(workspace, registry=registry, verify="hash")

    restored = _migration.rollback(workspace, registry=registry)

    assert moved.to_dict()["verify"] == "hash"
    assert restored.to_dict()["verify"] is None


def _half_removed_beside_an_updated_shared_copy(
    workspace: Path, registry: CollectionRegistry
) -> tuple[Path, Path]:
    """A move across devices, killed while it deletes the local copy."""
    local = _fake_collection(_local(workspace), "docs")
    _killed_at_planned(workspace, registry)
    shared = _shared(registry) / "docs"
    _migration._copy_dir(local, shared)
    (local / "documents.json").unlink()
    (shared / "documents.json").write_text(json.dumps({"body": "updated since"}))
    return local, shared


def test_rollback_refuses_a_half_removed_local_copy(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local, shared = _half_removed_beside_an_updated_shared_copy(workspace, registry)

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.rollback(workspace, registry=registry)

    message = str(refused.value)
    assert "incomplete, or it was changed" in message
    assert f"Move '{local}' away, put a copy of '{shared}' there" in message
    # The steps the message names.
    local.rename(workspace / "aside")
    _migration.shutil.copytree(shared, local)
    _migration.rollback(workspace, registry=registry)
    assert _body(local) == "updated since"
    assert _body(shared) == "updated since"
    assert not (workspace / "indexed.toml").exists()


def test_rollback_beside_an_edited_local_copy_names_a_way_to_keep_it(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local = _fake_collection(_local(workspace), "docs")
    _killed_at_planned(workspace, registry)
    (local / "documents.json").write_text(json.dumps({"body": "edited here"}))
    theirs = _fake_collection(_shared(registry), "docs", body="another project's")

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.rollback(workspace, registry=registry)

    assert "put it back in place of that copy" in str(refused.value)
    # The steps the message names.
    aside = local.rename(workspace / "aside")
    _migration.shutil.copytree(theirs, local)
    _migration.rollback(workspace, registry=registry)
    _migration.shutil.rmtree(local)
    aside.rename(local)
    assert _body(local) == "edited here"
    assert _body(theirs) == "another project's"
    assert registry.records() == []


def test_rollback_with_only_an_updated_shared_copy_says_how_to_use_it(
    workspace: Path, registry: CollectionRegistry
) -> None:
    local, shared = _half_removed_beside_an_updated_shared_copy(workspace, registry)
    _migration.shutil.rmtree(local)

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.rollback(workspace, registry=registry)

    message = str(refused.value)
    assert "your own collection and was updated since, put a copy of it" in message
    _migration.shutil.copytree(shared, local)
    _migration.rollback(workspace, registry=registry)
    assert _body(local) == "updated since"
    assert _body(shared) == "updated since"


def test_migrate_without_the_shared_copy_points_straight_to_rollback(
    workspace: Path, registry: CollectionRegistry
) -> None:
    _adopted_without_a_shared_copy(workspace, registry)
    local = _fake_collection(_local(workspace), "docs", body="made since")

    with pytest.raises(_migration.MigrationError) as refused:
        _migration.migrate(workspace, registry=registry)

    assert "Run --rollback" in str(refused.value)
    assert "move it away" not in str(refused.value)
    _migration.rollback(workspace, registry=registry)
    assert _body(local) == "made since"
    _migration.migrate(workspace, registry=registry)
    assert _body(_shared(registry) / "docs") == "made since"
