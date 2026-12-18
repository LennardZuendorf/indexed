"""v1 -> v2 migration service tests (core-v2/4, R7).

Model-FREE: ``mock_embedding`` patches ``build_embed_model`` (both the staging
build and the validation probe resolve it from ``embedding.local``), so no model
download/load is needed. A real v1 collection is written on disk in the exact v1
layout (``manifest.json`` without a ``version`` key + ``documents/<id>.json``),
so the offline path reads genuine stored content.

Covers the R7 scenarios at the service level: dry-run changes nothing; a failed
migration leaves v1 intact with no partial v2; offline migration needs no source
access; rollback restores the v1 dir byte-identical. Post-migration SEARCH parity
(needle top hit) needs real embeddings and lives in the system test.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from indexed.core.errors import CoreV2Error
from indexed.core.v2 import migration

from tests.unit.indexed.core.v2._engine_helpers import make_doc, mock_embedding


# --- fixtures / helpers ------------------------------------------------------


def _write_v1_collection(
    base: Path, name: str, docs: list[dict], *, reader: dict | None = None
) -> Path:
    """Write a real v1-layout collection: manifest.json (no version) + documents/."""
    coll = base / name
    (coll / "documents").mkdir(parents=True, exist_ok=True)
    num_chunks = sum(len(d.get("chunks") or []) for d in docs)
    manifest = {
        "collectionName": name,
        "createdTime": "2026-01-01T00:00:00+00:00",
        "updatedTime": "2026-01-02T00:00:00+00:00",
        "lastModifiedDocumentTime": "2026-01-02T00:00:00+00:00",
        "numberOfDocuments": len(docs),
        "numberOfChunks": num_chunks,
        "reader": reader or {"type": "localFiles", "basePath": "/corpus"},
        "indexers": [
            {"name": "indexer_FAISS_IndexFlatL2__embeddings_all-MiniLM-L6-v2"}
        ],
    }
    (coll / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    for doc in docs:
        (coll / "documents" / f"{doc['id']}.json").write_text(
            json.dumps(doc, indent=2), encoding="utf-8"
        )
    return coll


def _dir_fingerprint(root: Path) -> dict[str, str]:
    """Map each file's relative path -> sha256 of its bytes (for byte-identity)."""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = str(path.relative_to(root))
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _corpus() -> list[dict]:
    return [
        make_doc("alpha.txt", ["semantic search finds documents by meaning"]),
        make_doc(
            "needle.txt", ["penguin migration survey antarctic coastline", "more"]
        ),
    ]


# --- R7 scenario 1: dry-run changes nothing ----------------------------------


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    coll = _write_v1_collection(base, "c1", _corpus())
    before = _dir_fingerprint(coll)

    with mock_embedding(embed_dim=8):
        result = migration.migrate("c1", collections_path=str(base), dry_run=True)

    assert result.dry_run is True
    assert result.action == "dry-run"
    assert result.number_of_documents == 2
    assert result.number_of_chunks == 3
    assert "MiniLM" in result.embedding_model
    assert result.vector_store == "simple"
    # No file changed, no backup, no staging dir created.
    assert _dir_fingerprint(coll) == before
    assert not (base / "c1.v1-backup").exists()
    assert [p.name for p in base.iterdir()] == ["c1"]


# --- R7 scenario 3: offline migration without source access ------------------


def test_offline_migration_builds_v2_and_keeps_backup(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    _write_v1_collection(base, "c1", _corpus())
    v1_before = _dir_fingerprint(base / "c1")

    # No manifest_factory / connector_factory supplied — proves the default path
    # needs no source access (R7 offline scenario).
    with mock_embedding(embed_dim=8):
        result = migration.migrate("c1", collections_path=str(base))

    assert result.action == "migrate"
    assert result.validated is True
    assert result.number_of_documents == 2
    assert result.number_of_chunks == 3

    # <name> is now a v2 collection with the storage/ layout.
    manifest = json.loads((base / "c1" / "manifest.json").read_text())
    assert manifest["version"] == "2"
    assert manifest["engine"]["vectorStore"] == "simple"
    assert manifest["reader"]["type"] == "localFiles"  # reader block reused verbatim
    assert manifest["createdTime"] == "2026-01-01T00:00:00+00:00"  # preserved
    storage = {p.name for p in (base / "c1" / "storage").iterdir()}
    assert {
        "docstore.json",
        "index_store.json",
        "default__vector_store.json",
    } <= storage

    # The v1 collection is preserved byte-for-byte as the backup.
    backup = base / "c1.v1-backup"
    assert backup.is_dir()
    assert result.backup_path == str(backup)
    assert _dir_fingerprint(backup) == v1_before
    # No staging dir survives.
    assert not any(".tmp-" in p.name for p in base.iterdir())


def test_migration_accepts_mixed_naive_and_aware_modified_times(
    tmp_path: Path,
) -> None:
    """A v1 collection updated after the aware-write fix mixes both shapes (#279 B1).

    Pre-fix ``_latest_modified_time`` compared the parsed values directly and
    ``index migrate`` died with "can't compare offset-naive and offset-aware
    datetimes"; the legacy naive doc is now read as UTC for ordering.
    """
    base = tmp_path / "cols"
    _write_v1_collection(
        base,
        "c1",
        [
            make_doc("legacy-a.txt", ["alpha"], modified_time="2026-01-10T00:00:00"),
            make_doc("aware.txt", ["beta"], modified_time="2026-03-01T00:00:00+00:00"),
            make_doc("legacy-c.txt", ["gamma"], modified_time="2026-01-11T00:00:00"),
        ],
    )

    with mock_embedding(embed_dim=8):
        result = migration.migrate("c1", collections_path=str(base))

    assert result.action == "migrate"
    manifest = json.loads((base / "c1" / "manifest.json").read_text())
    assert manifest["lastModifiedDocumentTime"] == "2026-03-01T00:00:00+00:00"


# --- R7 scenario 2: failed migration leaves v1 intact, no partial v2 ---------


def test_failed_validation_leaves_v1_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "cols"
    coll = _write_v1_collection(base, "c1", _corpus())
    before = _dir_fingerprint(coll)

    def _boom(*args, **kwargs):
        raise CoreV2Error("validation boom")

    monkeypatch.setattr(migration, "_validate_migration", _boom)

    with mock_embedding(embed_dim=8):
        with pytest.raises(CoreV2Error, match="validation boom"):
            migration.migrate("c1", collections_path=str(base))

    # v1 fully intact; no backup, no partial v2, no staging left behind.
    assert _dir_fingerprint(coll) == before
    assert not (base / "c1.v1-backup").exists()
    assert not (base / ".indexed-migrations" / "c1").exists()


# --- R7 scenario 5: rollback restores byte-identical v1 ----------------------


def test_rollback_restores_byte_identical_v1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "cols"
    coll = _write_v1_collection(base, "c1", _corpus())
    before = _dir_fingerprint(coll)

    # Fail the final staging->dest swap AFTER the backup rename succeeded, so the
    # rollback (rename backup back) path runs.
    def _boom_swap(staging, dest):
        raise RuntimeError("swap boom")

    monkeypatch.setattr(migration, "_swap", _boom_swap)

    with mock_embedding(embed_dim=8):
        with pytest.raises(RuntimeError, match="swap boom"):
            migration.migrate("c1", collections_path=str(base))

    # The original v1 dir was renamed back into place, byte-identical.
    assert (base / "c1").is_dir()
    assert _dir_fingerprint(base / "c1") == before
    # Neither the backup nor the staging dir survive after rollback.
    assert not (base / "c1.v1-backup").exists()
    assert not (base / ".indexed-migrations" / "c1").exists()


# --- edge cases --------------------------------------------------------------


def test_migrate_missing_collection_errors(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    base.mkdir()
    with pytest.raises(CoreV2Error, match="does not exist"):
        migration.migrate("ghost", collections_path=str(base))


def test_migrate_already_v2_errors(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    # Build a v2 collection first (via a real offline migration).
    _write_v1_collection(base, "c1", _corpus())
    with mock_embedding(embed_dim=8):
        migration.migrate("c1", collections_path=str(base))
    # Now it's v2 → migrating again is a clear error.
    with pytest.raises(CoreV2Error, match="already a v2 collection"):
        migration.migrate("c1", collections_path=str(base))


def test_backup_collision_errors(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    _write_v1_collection(base, "c1", _corpus())
    (base / "c1.v1-backup").mkdir()  # stale backup blocks the swap
    with mock_embedding(embed_dim=8):
        with pytest.raises(CoreV2Error, match="backup already exists"):
            migration.migrate("c1", collections_path=str(base))
    # v1 untouched, still v1.
    assert "version" not in json.loads((base / "c1" / "manifest.json").read_text())


def test_purge_backup_cannot_start_migration(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    collection = _write_v1_collection(base, "c1", _corpus())
    before = _dir_fingerprint(collection)
    with pytest.raises(CoreV2Error, match="requires a completed migration"):
        migration.migrate("c1", collections_path=str(base), purge_backup=True)
    assert _dir_fingerprint(collection) == before
    assert not (base / "c1.v1-backup").exists()


def test_purge_backup_standalone_on_migrated_collection(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    _write_v1_collection(base, "c1", _corpus())
    with mock_embedding(embed_dim=8):
        migration.migrate("c1", collections_path=str(base))  # keeps backup
    assert (base / "c1.v1-backup").is_dir()

    # A second call with --purge-backup on the now-v2 collection cleans it up.
    result = migration.migrate("c1", collections_path=str(base), purge_backup=True)
    assert result.action == "purge-backup"
    assert result.backup_purged is True
    assert not (base / "c1.v1-backup").exists()


def test_purge_backup_standalone_reports_false_when_residual_files_remain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue #186: rmtree(ignore_errors=True) can silently leave the backup
    dir behind (e.g. a locked handle) — backup_purged must reflect that, not
    be hardcoded True, mirroring persist.replace_dir's post-check."""
    base = tmp_path / "cols"
    _write_v1_collection(base, "c1", _corpus())
    with mock_embedding(embed_dim=8):
        migration.migrate("c1", collections_path=str(base))  # keeps backup
    assert (base / "c1.v1-backup").is_dir()

    monkeypatch.setattr(migration.shutil, "rmtree", lambda *a, **kw: None)
    result = migration.migrate("c1", collections_path=str(base), purge_backup=True)

    assert result.action == "purge-backup"
    assert result.backup_purged is False
    assert (base / "c1.v1-backup").is_dir()


@pytest.mark.parametrize("operation", ["dry_run", "replaced_v2", "changed_backup"])
def test_purge_preserves_unverified_or_previewed_backup(
    tmp_path: Path, operation: str
) -> None:
    base = tmp_path / "cols"
    collection = _write_v1_collection(base, "c1", _corpus())
    with mock_embedding(embed_dim=8):
        migration.migrate("c1", collections_path=str(base))
    backup = base / "c1.v1-backup"
    if operation == "replaced_v2":
        manifest_path = collection / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        del manifest["legacyMigration"]
        manifest_path.write_text(json.dumps(manifest))
    elif operation == "changed_backup":
        (backup / "extra").write_text("a different backup")
    before = _dir_fingerprint(base)
    with pytest.raises(CoreV2Error, match="separately|Cannot verify"):
        migration.migrate(
            "c1",
            collections_path=str(base),
            purge_backup=True,
            dry_run=operation == "dry_run",
        )
    assert _dir_fingerprint(base) == before


@pytest.mark.parametrize("with_invalid_json", [False, True])
def test_purge_keeps_backup_when_current_store_is_broken(
    tmp_path: Path,
    with_invalid_json: bool,
) -> None:
    collection = _write_v1_collection(tmp_path, "c1", _corpus())
    with mock_embedding(embed_dim=8):
        migration.migrate("c1", collections_path=str(tmp_path))
    vector_store = collection / "storage" / "default__vector_store.json"
    if with_invalid_json:
        vector_store.write_text('{"embedding_dict": {}, "text_id_to_ref_doc_id": {}}')
    else:
        vector_store.unlink()
    before = _dir_fingerprint(tmp_path / "c1.v1-backup")
    with pytest.raises(CoreV2Error, match="Cannot verify the current v2 index"):
        migration.migrate("c1", collections_path=str(tmp_path), purge_backup=True)
    assert _dir_fingerprint(tmp_path / "c1.v1-backup") == before


def test_purge_backup_without_backup_gives_dedicated_error(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    _write_v1_collection(base, "c1", _corpus())
    # Migrate then explicitly purge to leave a v2 collection with no backup.
    with mock_embedding(embed_dim=8):
        migration.migrate("c1", collections_path=str(base))
    migration.migrate("c1", collections_path=str(base), purge_backup=True)
    assert not (base / "c1.v1-backup").exists()

    # --purge-backup again (no backup remains) reports a dedicated "no backup to
    # purge" message, NOT the misleading "already a v2 collection" fall-through.
    with pytest.raises(CoreV2Error, match="No backup to purge"):
        migration.migrate("c1", collections_path=str(base), purge_backup=True)


def test_from_source_requires_manifest_factory(tmp_path: Path) -> None:
    base = tmp_path / "cols"
    _write_v1_collection(base, "c1", _corpus())
    with pytest.raises(CoreV2Error, match="--from-source requires"):
        migration.migrate("c1", collections_path=str(base), from_source=True)


def test_from_source_rebuilds_from_live_source(tmp_path: Path) -> None:
    """--from-source re-reads via manifest_factory (full corpus), not stored docs."""
    from tests.unit.indexed.core.v2._engine_helpers import (
        make_update_manifest_factory,
    )

    base = tmp_path / "cols"
    # Stored (offline) content differs from what the "live source" returns, so we
    # can prove the source path was used.
    _write_v1_collection(
        base,
        "c1",
        [make_doc("stored.txt", ["old stored content"])],
        reader={
            "type": "localFiles",
            "basePath": str(tmp_path),
            "includePatterns": ["*.txt"],
            "excludePatterns": [],
            "excludedDirs": [".git"],
            "respectGitignore": True,
            "changeTracking": "auto",
        },
    )
    fresh = [
        make_doc("fresh_a.txt", ["fresh source alpha"]),
        make_doc("fresh_b.txt", ["fresh source beta", "second chunk"]),
    ]
    factory = make_update_manifest_factory(fresh)

    with mock_embedding(embed_dim=8):
        result = migration.migrate(
            "c1",
            collections_path=str(base),
            from_source=True,
            manifest_factory=factory,
        )

    assert result.from_source is True
    assert result.number_of_documents == 2  # from the live source, not the 1 stored
    manifest = json.loads((base / "c1" / "manifest.json").read_text())
    assert manifest["version"] == "2"
    assert manifest["numberOfDocuments"] == 2
    docstore = json.loads((base / "c1" / "storage" / "docstore.json").read_text())
    node_ids = set(docstore["docstore/data"].keys())
    assert any(nid.startswith("fresh_a.txt") for nid in node_ids)
    assert not any(nid.startswith("stored.txt") for nid in node_ids)


def test_scope_and_chunk_validation_leave_old_snapshot_intact(tmp_path: Path) -> None:
    collection = _write_v1_collection(tmp_path, "c1", _corpus())

    def forbidden_factory(*args):
        pytest.fail("Migration opened an unverified source")

    with pytest.raises(CoreV2Error, match="recorded source scope"):
        migration.migrate(
            "c1",
            collections_path=str(tmp_path),
            from_source=True,
            manifest_factory=forbidden_factory,
        )
    document = collection / "documents" / "needle.txt.json"
    raw = json.loads(document.read_text())
    raw["chunks"].pop()
    document.write_text(json.dumps(raw))
    before = _dir_fingerprint(collection)
    with pytest.raises(CoreV2Error, match="chunk count mismatch"):
        migration.migrate("c1", collections_path=str(tmp_path))
    assert _dir_fingerprint(collection) == before


def test_retargeted_files_root_blocks_live_reads_but_keeps_offline_upgrade(
    tmp_path: Path,
) -> None:
    from indexed.core.engine import SourceConfig, update

    original = tmp_path / "source"
    original.mkdir()
    outside = tmp_path / "other-source"
    outside.mkdir()
    original.rmdir()
    try:
        original.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("This platform does not allow creating a symlink")
    base = tmp_path / "collections"
    collection = _write_v1_collection(
        base,
        "c1",
        _corpus(),
        reader={
            "type": "localFiles",
            "basePath": str(original),
            "includePatterns": ["*.txt"],
            "excludePatterns": [],
            "excludedDirs": [".git"],
            "respectGitignore": True,
            "changeTracking": "auto",
        },
    )
    (collection / "state.json").write_text(
        json.dumps(
            {
                "file_hashes": {"alpha.txt": "first", "needle.txt": "second"},
            }
        )
    )

    def forbidden_factory(*args):
        pytest.fail("A reader opened a retargeted source directory")

    with pytest.raises(CoreV2Error, match="resolves to a different directory"):
        migration.migrate(
            "c1",
            collections_path=str(base),
            from_source=True,
            manifest_factory=forbidden_factory,
        )
    with mock_embedding(embed_dim=8):
        result = migration.migrate("c1", collections_path=str(base))
    assert result.validated
    with pytest.raises(CoreV2Error, match="resolves to a different directory"):
        update(
            [SourceConfig(name="c1", type="localFiles", base_url_or_path="")],
            collections_path=str(base),
            manifest_factory=forbidden_factory,
        )


def test_retry_reopens_candidate_after_backup_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collection = _write_v1_collection(tmp_path, "c1", _corpus())
    before = _dir_fingerprint(collection)

    def stopped(*args):
        raise KeyboardInterrupt

    with mock_embedding(embed_dim=8):
        with monkeypatch.context() as patch:
            patch.setattr(migration, "_swap", stopped)
            with pytest.raises(KeyboardInterrupt):
                migration.migrate("c1", collections_path=str(tmp_path))
        assert not collection.exists()
        backup = tmp_path / "c1.v1-backup"
        assert _dir_fingerprint(backup) == before
        result = migration.migrate("c1", collections_path=str(tmp_path))
    assert result.validated
    assert _dir_fingerprint(backup) == before
    assert json.loads((collection / "manifest.json").read_text())["version"] == "2"


def test_late_destination_collision_preserves_all_generations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collection = _write_v1_collection(tmp_path, "c1", _corpus())
    old_files = _dir_fingerprint(collection)
    original_swap = migration._swap

    def conflicting_swap(staging: Path, destination: Path) -> None:
        destination.mkdir()
        original_swap(staging, destination)

    monkeypatch.setattr(migration, "_swap", conflicting_swap)
    with mock_embedding(embed_dim=8):
        with pytest.raises(CoreV2Error, match="requires review"):
            migration.migrate("c1", collections_path=str(tmp_path))

    assert collection.is_dir() and not list(collection.iterdir())
    assert _dir_fingerprint(tmp_path / "c1.v1-backup") == old_files
    assert (tmp_path / ".indexed-migrations" / "c1" / "manifest.json").is_file()


def test_unfinished_storage_relocation_blocks_upgrade(tmp_path: Path) -> None:
    base = tmp_path / "data" / "collections"
    collection = _write_v1_collection(base, "c1", _corpus())
    old_files = _dir_fingerprint(collection)
    journal = base.parent / "registry-migration-fixture.json"
    journal.write_text(
        json.dumps(
            {
                "completed_at": None,
                "steps": [
                    {
                        "state": "planned",
                        "source": str(collection),
                        "target": str(tmp_path / "other" / "c1"),
                    }
                ],
            }
        )
    )
    with pytest.raises(CoreV2Error, match="unfinished storage relocation"):
        migration.migrate("c1", collections_path=str(base))
    assert _dir_fingerprint(collection) == old_files
    assert not (base / "c1.v1-backup").exists()


def test_collection_guard_uses_one_lock_for_first_creation_case_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from indexed.core import collection_guard as guard

    store = tmp_path / "Storage"
    store.mkdir()
    alias = tmp_path / "storage"
    if not alias.is_dir() or not alias.samefile(store):
        pytest.skip("Filesystem preserves distinct case aliases")
    first = store / "Collection"
    second = alias / "collection"
    calls = []
    monkeypatch.setattr(guard, "_lock_file", calls.append)

    with guard.collection_guard(first, second):
        with guard.collection_guard(second):
            assert len(calls) == 1

    assert not first.exists()
