"""Exercise the CLI upgrade using a saved files store from base 4324263."""

from __future__ import annotations

import json
import shutil
import socket
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from tests.conftest import model_available

runner = CliRunner()

pytestmark = pytest.mark.skipif(
    not model_available(),
    reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
)

NEEDLE_QUERY = "The frangible pin secures the pump"
FIXTURE = Path(__file__).parents[1] / "fixtures" / "legacy-files-store"


def _copy_v1(collection: str, store: Path, source: Path) -> Path:
    directory = store / collection
    shutil.copytree(FIXTURE, directory)
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["collectionName"] = collection
    manifest["reader"]["basePath"] = str(source)
    manifest_path.write_text(json.dumps(manifest))
    return directory


def _migrate(collection: str, *flags: str, log_level: str = "ERROR"):
    return runner.invoke(
        app,
        [
            "--local",
            "--simple-output",
            "--log-level",
            log_level,
            "index",
            "migrate",
            collection,
            *flags,
        ],
    )


def _search(query: str, collection: str, *, limit: int = 5) -> dict:
    result = runner.invoke(
        app,
        [
            "--local",
            "--simple-output",
            "--log-level",
            "ERROR",
            "search",
            query,
            "--collection",
            collection,
            "--limit",
            str(limit),
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _search_all(query: str, *, limit: int = 5) -> dict:
    """Search ALL collections (no ``--collection``) — exercises the discovery
    path (``_existing_collection_names``) a single-collection search bypasses."""
    result = runner.invoke(
        app,
        [
            "--local",
            "--simple-output",
            "--log-level",
            "ERROR",
            "search",
            query,
            "--limit",
            str(limit),
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _inspect_all() -> list:
    """List ALL collections via ``inspect`` (no name) — the all-collections
    discovery surface (``_existing_collection_names``)."""
    result = runner.invoke(
        app,
        ["--local", "--simple-output", "--log-level", "ERROR", "inspect"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _fingerprint(root: Path) -> dict:
    import hashlib

    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_v1_to_v2_migration_lifecycle(local_workspace, files_corpus: Path) -> None:
    ws = local_workspace
    collection = "files-migrate"

    coll_dir = _copy_v1(collection, ws.collections_dir, files_corpus)
    v1_manifest = json.loads((coll_dir / "manifest.json").read_text())
    assert "version" not in v1_manifest  # unmarked == v1

    assert collection in {record["name"] for record in _inspect_all()}

    # --- dry-run changes nothing (R7 scenario 1) --------------------------
    before = _fingerprint(coll_dir)
    dry = _migrate(collection, "--dry-run")
    assert dry.exit_code == 0, dry.stdout + dry.stderr
    dry_payload = json.loads(dry.stdout)
    assert dry_payload["status"] == "dry-run"
    assert dry_payload["dry_run"] is True
    assert dry_payload["documents"] == v1_manifest["numberOfDocuments"]
    assert "MiniLM" in dry_payload["embedding_model"]
    assert dry_payload["vector_store"] == "simple"
    assert _fingerprint(coll_dir) == before  # byte-identical
    assert not (ws.collections_dir / f"{collection}.v1-backup").exists()

    # --- offline migration (no --from-source, no creds) -------------------
    migrated = _migrate(collection)
    assert migrated.exit_code == 0, migrated.stdout + migrated.stderr
    mig_payload = json.loads(migrated.stdout)
    assert mig_payload["status"] == "migrate"
    assert mig_payload["validated"] is True

    v2_manifest = json.loads((coll_dir / "manifest.json").read_text())
    assert v2_manifest["version"] == "2"
    assert v2_manifest["engine"]["vectorStore"] == "simple"
    assert v2_manifest["numberOfDocuments"] == v1_manifest["numberOfDocuments"]

    # The v1 collection is preserved as the backup.
    backup = ws.collections_dir / f"{collection}.v1-backup"
    assert backup.is_dir()
    assert (backup / "manifest.json").is_file()
    assert "version" not in json.loads((backup / "manifest.json").read_text())

    # --- search parity: same needle query tops the migrated v2 (scenario 4)
    v2_hit = _search(NEEDLE_QUERY, collection)
    assert v2_hit["documents"][0]["id"] == "pump.md"
    assert "frangible pin" in v2_hit["documents"][0]["hits"][0]["text"].lower()

    # --- the retained <name>.v1-backup must NOT be discoverable/searchable ---
    # (pre-merge fix): while the backup is still on disk, the all-collections
    # surfaces (inspect/search WITHOUT --collection) must exclude it — else it
    # is listed AND searched, duplicating the migrated needle hit until purge.
    assert backup.is_dir()  # the backup is present for this check to be meaningful
    backup_name = f"{collection}.v1-backup"

    inspected = _inspect_all()
    listed = {c["name"] for c in inspected}
    assert collection in listed
    assert backup_name not in listed, f"backup surfaced in inspect: {sorted(listed)}"

    all_hits = _search_all(NEEDLE_QUERY)
    hit_collections = {d["collection"] for d in all_hits["documents"]}
    assert backup_name not in hit_collections, (
        f"backup searched (duplicate hits): {sorted(hit_collections)}"
    )
    # The needle is returned from the migrated v2 collection ONLY — not also
    # from the backup (which would be a duplicate hit).
    needle_collections = {
        d["collection"] for d in all_hits["documents"] if d["id"] == "pump.md"
    }
    assert needle_collections == {collection}, needle_collections

    # --- standalone --purge-backup cleans up the backup -------------------
    purged = _migrate(collection, "--purge-backup")
    assert purged.exit_code == 0, purged.stdout + purged.stderr
    assert json.loads(purged.stdout)["status"] == "purge-backup"
    assert not backup.exists()
    # The migrated collection still works after the backup is gone.
    assert _search(NEEDLE_QUERY, collection)["documents"][0]["id"] == "pump.md"


def test_offline_migration_makes_no_network_connections(
    local_workspace, files_corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R7 offline default at the system level: a default migrate (cached model)
    opens zero outbound connections — the credential-free stored-content path."""
    collection = "files-migrate-offline"
    _copy_v1(collection, local_workspace.collections_dir, files_corpus)

    class _NetworkAttempt(Exception):
        pass

    def _blocked_connect(self, address):  # noqa: ANN001
        raise _NetworkAttempt(f"network connect attempted: {address}")

    def _blocked_getaddrinfo(*args, **kwargs):  # noqa: ANN002, ANN003
        raise _NetworkAttempt(f"dns lookup attempted: {args}")

    monkeypatch.setattr(socket.socket, "connect", _blocked_connect)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked_getaddrinfo)

    migrated = _migrate(collection)
    assert migrated.exit_code == 0, migrated.stdout + migrated.stderr
    assert json.loads(migrated.stdout)["status"] == "migrate"

    payload = _search(NEEDLE_QUERY, collection)
    assert payload["documents"][0]["id"] == "pump.md"


def test_first_migrated_files_update_uses_saved_deletion_state(local_workspace) -> None:
    source = local_workspace.root / "source"
    source.mkdir()
    file = source / "pump.md"
    file.write_text("The frangible pin secures the pump.")
    collection = "deleted-after-migration"
    directory = _copy_v1(collection, local_workspace.collections_dir, source)
    old_tracker = (directory / "state.json").read_bytes()
    migrated = _migrate(collection)
    assert migrated.exit_code == 0, migrated.stdout + migrated.stderr
    assert (directory / "state.json").read_bytes() == old_tracker

    file.unlink()
    updated = runner.invoke(app, ["--local", "index", "update", collection])
    assert updated.exit_code == 0, updated.stdout + updated.stderr
    assert (
        json.loads((directory / "manifest.json").read_text())["numberOfDocuments"] == 0
    )


@pytest.mark.parametrize("flags", [("--dry-run",), ("--dry-run", "--purge-backup")])
def test_cli_preview_on_absent_local_store_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: tuple[str, ...],
) -> None:
    from indexed.config import reload

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    isolated_home = tmp_path / "home"
    isolated_home.mkdir()
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("HOME", str(isolated_home))
    reload()
    before = tuple(sorted(tmp_path.rglob("*")))
    result = _migrate("missing", *flags, log_level="DEBUG")
    assert result.exit_code == 1, result.stdout + result.stderr
    assert tuple(sorted(tmp_path.rglob("*"))) == before
