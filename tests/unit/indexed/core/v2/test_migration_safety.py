"""An upgrade that cannot finish safely must refuse and keep every saved byte."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

from indexed.core import collection_guard as guard
from indexed.core.errors import CoreV2Error
from indexed.core.v2 import migration, migration_disk
from tests.unit.indexed.core.v2._engine_helpers import make_doc, mock_embedding
from tests.unit.indexed.core.v2.test_migration import (
    _corpus,
    _dir_fingerprint,
    _write_v1_collection,
)

TRACKER = {"file_hashes": {"alpha.txt": "first", "needle.txt": "second"}}


def _reader(root: Path, **overrides: Any) -> dict[str, Any]:
    return {
        "type": "localFiles",
        "basePath": str(root),
        "includePatterns": ["*.txt"],
        "excludePatterns": [],
        "excludedDirs": [".git"],
        "respectGitignore": True,
        "changeTracking": "auto",
        **overrides,
    }


def _edit_json(path: Path, change: Callable[[dict], object]) -> None:
    raw = json.loads(path.read_text())
    change(raw)
    path.write_text(json.dumps(raw))


@pytest.fixture
def interrupted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A store stopped between moving the original aside and publishing v2."""
    source = tmp_path / "source"
    source.mkdir()
    base = tmp_path / "cols"
    collection = _write_v1_collection(base, "c1", _corpus(), reader=_reader(source))
    (collection / "state.json").write_text(json.dumps(TRACKER))

    def stopped(*args: object) -> None:
        raise KeyboardInterrupt

    with mock_embedding(embed_dim=8), monkeypatch.context() as patch:
        patch.setattr(migration, "_swap", stopped)
        with pytest.raises(KeyboardInterrupt):
            migration.migrate("c1", collections_path=str(base))
    assert not collection.exists()
    return base


def test_resume_publishes_a_live_collection_with_its_tracker(interrupted: Path) -> None:
    with mock_embedding(embed_dim=8):
        result = migration.migrate("c1", collections_path=str(interrupted))

    collection = interrupted / "c1"
    assert result.validated
    assert json.loads((collection / "state.json").read_text()) == TRACKER
    guard.assert_live_scope(collection)


def _change_storage(base: Path) -> None:
    (base / ".indexed-migrations/c1/storage/extra").write_text("not ours")


def _change_tracker(base: Path) -> None:
    (base / ".indexed-migrations/c1/state.json").write_text("{}")


def _rename_candidate(base: Path) -> None:
    _edit_json(
        base / ".indexed-migrations/c1/manifest.json",
        lambda raw: raw.update(collectionName="other"),
    )


def _wrong_chunk_total(base: Path) -> None:
    _edit_json(
        base / ".indexed-migrations/c1/manifest.json",
        lambda raw: raw.update(numberOfChunks=99),
    )


def _change_backup(base: Path) -> None:
    (base / "c1.v1-backup/extra").write_text("not ours")


def _lose_manifest(base: Path) -> None:
    (base / ".indexed-migrations/c1/manifest.json").unlink()


def _link_manifest(base: Path) -> None:
    manifest = base / ".indexed-migrations/c1/manifest.json"
    outside = base.parent / "manifest.json"
    manifest.rename(outside)
    manifest.symlink_to(outside)


@pytest.mark.parametrize(
    "tamper",
    [
        _change_storage,
        _change_tracker,
        _rename_candidate,
        _wrong_chunk_total,
        _change_backup,
        _lose_manifest,
        _link_manifest,
    ],
)
def test_resume_refuses_an_unverified_candidate(
    interrupted: Path, tamper: Callable[[Path], None]
) -> None:
    tamper(interrupted)
    before = _dir_fingerprint(interrupted)

    with mock_embedding(embed_dim=8):
        with pytest.raises(CoreV2Error, match="requires review"):
            migration.migrate("c1", collections_path=str(interrupted))

    assert _dir_fingerprint(interrupted) == before
    assert not (interrupted / "c1").exists()


def test_resume_refuses_a_candidate_that_finds_nothing(
    interrupted: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(migration, "_probe_search", lambda *args: False)
    with pytest.raises(CoreV2Error, match="requires review"):
        migration.migrate("c1", collections_path=str(interrupted))
    assert (interrupted / "c1.v1-backup/manifest.json").is_file()


@pytest.mark.parametrize(
    "options",
    [
        {"dry_run": True},
        {"purge_backup": True},
        {"from_source": True, "manifest_factory": lambda *args: pytest.fail("read")},
    ],
)
def test_only_a_plain_retry_resumes(interrupted: Path, options: dict) -> None:
    before = _dir_fingerprint(interrupted)
    with pytest.raises(CoreV2Error, match="requires review"):
        migration.migrate("c1", collections_path=str(interrupted), **options)
    assert _dir_fingerprint(interrupted) == before


def test_leftover_staging_never_replaces_the_original(tmp_path: Path) -> None:
    collection = _write_v1_collection(tmp_path, "c1", _corpus())
    staging = tmp_path / ".indexed-migrations/c1"
    staging.mkdir(parents=True)
    before = _dir_fingerprint(collection)
    with pytest.raises(CoreV2Error, match="original collection is still at"):
        migration.migrate("c1", collections_path=str(tmp_path))
    assert _dir_fingerprint(collection) == before
    assert staging.is_dir()


def test_a_lone_backup_is_reported_not_guessed_at(tmp_path: Path) -> None:
    _write_v1_collection(tmp_path, "c1", _corpus()).rename(tmp_path / "c1.v1-backup")
    with pytest.raises(CoreV2Error, match="Only the backup at") as error:
        migration._resume_publication(
            tmp_path / ".indexed-migrations/c1",
            tmp_path / "c1",
            tmp_path / "c1.v1-backup",
        )
    assert str(tmp_path / "c1.v1-backup") in str(error.value)
    assert (tmp_path / "c1.v1-backup/manifest.json").is_file()


def test_a_write_during_the_upgrade_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    collection = _write_v1_collection(tmp_path, "c1", _corpus())
    validate = migration._validate_migration

    def write_meanwhile(*args: Any) -> None:
        validate(*args)
        (collection / "late.txt").write_text("another writer")

    monkeypatch.setattr(migration, "_validate_migration", write_meanwhile)
    with mock_embedding(embed_dim=8):
        with pytest.raises(CoreV2Error, match="changed during migration"):
            migration.migrate("c1", collections_path=str(tmp_path))

    assert (collection / "late.txt").is_file()
    assert "version" not in json.loads((collection / "manifest.json").read_text())
    assert not (tmp_path / "c1.v1-backup").exists()


def test_a_failed_rollback_keeps_both_generations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _dir_fingerprint(_write_v1_collection(tmp_path, "c1", _corpus()))
    rename = migration.rename_exclusive

    def only_the_backup_rename(source: Path, destination: Path) -> None:
        if destination.name != "c1.v1-backup":
            raise OSError("disk detached")
        rename(source, destination)

    monkeypatch.setattr(migration, "rename_exclusive", only_the_backup_rename)
    with mock_embedding(embed_dim=8):
        with pytest.raises(CoreV2Error, match="requires review"):
            migration.migrate("c1", collections_path=str(tmp_path))

    assert _dir_fingerprint(tmp_path / "c1.v1-backup") == before
    assert (tmp_path / ".indexed-migrations/c1/manifest.json").is_file()


def _break_document(collection: Path) -> None:
    (collection / "documents/alpha.txt.json").write_text("{")


def _repeat_document(collection: Path) -> None:
    documents = collection / "documents"
    (documents / "copy.json").write_text((documents / "alpha.txt.json").read_text())


def _lose_documents(collection: Path) -> None:
    (collection / "documents").rename(collection / "elsewhere")


def _invalid_reader(collection: Path) -> None:
    _edit_json(collection / "manifest.json", lambda raw: raw.update(reader=["x"]))


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (_break_document, "Could not read stored document"),
        (_repeat_document, "duplicate document ID"),
        (_lose_documents, "Stored documents are missing"),
        (_invalid_reader, "invalid source manifest"),
    ],
)
def test_damaged_v1_data_is_reported_not_skipped(
    tmp_path: Path, damage: Callable[[Path], None], message: str
) -> None:
    collection = _write_v1_collection(tmp_path, "c1", _corpus())
    damage(collection)
    before = _dir_fingerprint(collection)
    with pytest.raises(CoreV2Error, match=message):
        migration.migrate("c1", collections_path=str(tmp_path))
    assert _dir_fingerprint(collection) == before


def test_a_collection_without_chunks_is_not_upgraded(tmp_path: Path) -> None:
    _write_v1_collection(tmp_path, "c1", [make_doc("empty.txt", [])])
    with pytest.raises(CoreV2Error, match="No documents with searchable chunks"):
        migration.migrate("c1", collections_path=str(tmp_path))


def test_a_linked_collection_is_not_upgraded(tmp_path: Path) -> None:
    real = _write_v1_collection(tmp_path / "elsewhere", "c1", _corpus())
    base = tmp_path / "cols"
    base.mkdir()
    (base / "c1").symlink_to(real, target_is_directory=True)
    before = _dir_fingerprint(real)
    with pytest.raises(CoreV2Error, match="symlink"):
        migration.migrate("c1", collections_path=str(base))
    with pytest.raises(CoreV2Error, match="through a symlink"):
        migration.migrate("c1", collections_path=str(base), dry_run=True)
    assert _dir_fingerprint(real) == before


@pytest.mark.parametrize(
    ("probe", "message"),
    [
        ({"error": "store unreadable"}, "store unreadable"),
        ({"results": []}, "probe search returned no results"),
    ],
)
def test_an_unsearchable_candidate_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probe: dict, message: str
) -> None:
    from indexed.core.v2 import retrieval

    collection = _write_v1_collection(tmp_path, "c1", _corpus())
    before = _dir_fingerprint(collection)
    monkeypatch.setattr(
        retrieval, "search", lambda query, configs, **kwargs: {configs[0].name: probe}
    )
    with mock_embedding(embed_dim=8):
        with pytest.raises(CoreV2Error, match=message):
            migration.migrate("c1", collections_path=str(tmp_path))
    assert _dir_fingerprint(collection) == before
    assert not (tmp_path / "c1.v1-backup").exists()


def test_a_candidate_that_lost_text_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    collection = _write_v1_collection(tmp_path, "c1", _corpus())
    before = _dir_fingerprint(collection)
    load = migration._load_staged_context

    def lose_one_chunk(*args: Any) -> Any:
        context = load(*args)
        context.docstore.delete_document(next(iter(context.docstore.docs)))
        return context

    monkeypatch.setattr(migration, "_load_staged_context", lose_one_chunk)
    with mock_embedding(embed_dim=8):
        with pytest.raises(CoreV2Error, match="saved document chunks changed"):
            migration.migrate("c1", collections_path=str(tmp_path))
    assert _dir_fingerprint(collection) == before


def test_exclusive_rename_never_replaces_an_empty_directory(tmp_path: Path) -> None:
    source, destination = tmp_path / "source", tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    with pytest.raises(OSError):
        migration_disk.rename_exclusive(source, destination)
    assert source.is_dir() and destination.is_dir()


def test_fingerprint_rejects_what_it_cannot_hash(tmp_path: Path) -> None:
    with pytest.raises(CoreV2Error, match="Expected a collection directory"):
        migration_disk.directory_fingerprint(tmp_path / "missing")
    (tmp_path / "link").symlink_to(tmp_path / "missing")
    with pytest.raises(CoreV2Error, match="Unsupported migration entry"):
        migration_disk.directory_fingerprint(tmp_path)


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": "jira"},
        {"basePath": "relative"},
        {"basePath": None},
        {"respectGitignore": None},
        {"changeTracking": "unknown"},
        {"includePatterns": []},
        {"excludePatterns": [1]},
        {"excludedDirs": None},
    ],
)
def test_incomplete_source_scope_is_not_trusted(
    tmp_path: Path, overrides: dict
) -> None:
    assert migration_disk.files_scope_is_known(_reader(tmp_path))
    assert not migration_disk.files_scope_is_known(_reader(tmp_path, **overrides))


@pytest.mark.parametrize(
    "state",
    [
        "{",
        "[]",
        "{}",
        '{"file_hashes": {"other.txt": "x"}}',
        '{"file_hashes": {"alpha.txt": 1}}',
        '{"file_hashes": {"alpha.txt": "x"}, "file_sizes": []}',
        '{"file_hashes": {"alpha.txt": "x"}, "file_sizes": {"alpha.txt": "1"}}',
    ],
)
def test_a_tracker_that_cannot_account_for_files_is_dropped(
    tmp_path: Path, state: str
) -> None:
    (tmp_path / "state.json").write_text(state)
    assert migration_disk.tracker_state(tmp_path, {"alpha.txt"}) is None
    valid = '{"file_hashes": {"alpha.txt": "x"}, "file_sizes": {"alpha.txt": 1}}'
    (tmp_path / "state.json").write_text(valid)
    assert migration_disk.tracker_state(tmp_path, {"alpha.txt"}) == valid.encode()


@pytest.mark.parametrize(
    "journal", ["{", '{"steps": null}', '{"steps": ["x"]}', '{"steps": [{}]}']
)
def test_an_unreadable_relocation_blocks_the_upgrade(
    tmp_path: Path, journal: str
) -> None:
    base = tmp_path / "data" / "collections"
    collection = _write_v1_collection(base, "c1", _corpus())
    (base.parent / "registry-migration-fixture.json").write_text(journal)
    before = _dir_fingerprint(collection)
    with pytest.raises(CoreV2Error, match="Cannot verify pending storage relocation"):
        migration.migrate("c1", collections_path=str(base))
    assert _dir_fingerprint(collection) == before


@pytest.mark.parametrize(
    "step", [{"state": "linked"}, {"state": "planned", "source": "/x/other"}]
)
def test_a_settled_or_unrelated_relocation_does_not_block(
    tmp_path: Path, step: dict
) -> None:
    base = tmp_path / "data" / "collections"
    collection = _write_v1_collection(base, "c1", _corpus())
    paths = {"source": str(collection), "target": str(tmp_path / "other")}
    (base.parent / "registry-migration-fixture.json").write_text(
        json.dumps({"completed_at": None, "steps": [{**paths, **step}]})
    )
    guard.assert_relocation_inactive(collection)


def test_the_guard_refuses_linked_locks(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / guard.LOCK_DIRECTORY).symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(CoreV2Error, match="lock directory .* is a symlink"):
        with guard.collection_guard(tmp_path / "c1"):
            pytest.fail("entered without a lock")


def test_a_migrated_snapshot_without_a_known_root_stays_read_only(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"legacyMigration": {"liveScope": false}}')
    with pytest.raises(CoreV2Error, match="migrated snapshot"):
        guard.assert_live_scope(tmp_path)
    manifest.write_text('{"legacyMigration": {"liveScope": true}, "reader": {}}')
    with pytest.raises(CoreV2Error, match="no recorded absolute root"):
        guard.assert_live_scope(tmp_path)
    manifest.write_text("{}")
    guard.assert_live_scope(tmp_path)
