"""Collection locks, and the data that earlier v1 upgrades left on disk."""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path

import pytest

from indexed.core import collection_guard as guard
from indexed.core import engine
from indexed.core.errors import CoreV2Error
from indexed.core.recovery import recover_stranded
from indexed.protocols.models import SourceConfig
from indexed.utils.publish_lock import reading
from tests.unit.indexed.core.test_recovery import dead_pid


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and guard.LOCK_DIRECTORY not in path.parts
    }


def test_leftovers_are_never_collections_and_recovery_keeps_them(
    tmp_path: Path, seed_v2_collection
) -> None:
    for name in (
        "docs",
        "docs.v1-backup",
        "alone.v1-backup",
        "docs.tmp-0-relocation",
        "alone.tmp-0-relocation",
        ".indexed-migrations/docs",
    ):
        seed_v2_collection(tmp_path, name, documents=[{"id": "a", "text": "a"}])
    before = _files(tmp_path)

    outcome = recover_stranded(tmp_path)

    assert not outcome.changed
    assert [row.name for row in engine.inspect(collections_path=str(tmp_path))] == [
        "docs"
    ]
    assert _files(tmp_path) == before


@pytest.mark.parametrize("leftover", ["docs.v1-backup", ".indexed-migrations/docs"])
def test_a_refusal_names_a_leftover_that_can_be_moved_away(
    tmp_path: Path, seed_v2_collection, leftover: str
) -> None:
    store = tmp_path / "store"
    seed_v2_collection(store, "docs", documents=[{"id": "a", "text": "a"}])
    seed_v2_collection(store, leftover, documents=[{"id": "a", "text": "a"}])

    for refused in (engine.preflight_create, lambda *a: engine.clear([a[0]], a[1])):
        with pytest.raises(CoreV2Error) as excinfo:
            refused("docs", str(store))
        assert f"Move it to a folder outside '{store}'" in str(excinfo.value)
        assert f"'{store / leftover}'" in str(excinfo.value)
    assert (store / "docs").is_dir()

    shutil.move(store / leftover, tmp_path / "kept")

    engine.preflight_create("docs", str(store))
    engine.clear(["docs"], str(store))
    assert not (store / "docs").exists()
    assert (tmp_path / "kept" / "manifest.json").is_file()


def test_a_leftover_beside_a_stranded_collection_has_one_remedy(
    tmp_path: Path, seed_v2_collection
) -> None:
    store = tmp_path / "store"
    for name in (f"docs.trash-{dead_pid()}", "docs.v1-backup"):
        seed_v2_collection(store, name, documents=[{"id": "a", "text": "a"}])

    with pytest.raises(CoreV2Error) as excinfo:
        engine.status(["docs"], collections_path=str(store))
    assert str(excinfo.value) == (
        f"Collection 'docs' has data of an earlier upgrade at "
        f"'{store / 'docs.v1-backup'}'. Move it to a folder outside '{store}', "
        "then retry."
    )

    shutil.move(store / "docs.v1-backup", tmp_path / "kept")

    (row,) = engine.status(["docs"], collections_path=str(store))
    assert row.name == "docs"


def test_a_backup_does_not_block_updates(tmp_path: Path, seed_v2_collection) -> None:
    for name in ("docs", "docs.v1-backup"):
        seed_v2_collection(tmp_path, name, documents=[{"id": "a", "text": "a"}])
    engine.require_live_source("docs", str(tmp_path))


def test_an_upgraded_collection_is_live_only_with_a_verified_scope(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "manifest.json"

    def write(live: bool, reader: dict) -> None:
        raw = {"legacyMigration": {"liveScope": live}, "reader": reader}
        manifest.write_text(json.dumps(raw))

    write(False, {"basePath": str(tmp_path)})
    with pytest.raises(CoreV2Error, match="migrated snapshot"):
        guard.assert_live_scope(tmp_path)
    write(True, {})
    with pytest.raises(CoreV2Error, match="no recorded absolute root"):
        guard.assert_live_scope(tmp_path)
    write(True, {"basePath": str(tmp_path.resolve())})
    guard.assert_live_scope(tmp_path)
    manifest.write_text("{}")
    guard.assert_live_scope(tmp_path)


def test_a_retargeted_root_is_not_read(tmp_path: Path, seed_v2_collection) -> None:
    root = tmp_path / "source"
    outside = tmp_path / "other"
    outside.mkdir()
    try:
        root.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("This platform does not allow creating a symlink")
    store = tmp_path / "store"
    collection = seed_v2_collection(store, "docs", documents=[{"id": "a", "text": "a"}])
    raw = json.loads((collection / "manifest.json").read_text())
    raw["reader"]["basePath"] = str(root)
    raw["legacyMigration"] = {"liveScope": True}
    (collection / "manifest.json").write_text(json.dumps(raw))

    with pytest.raises(CoreV2Error, match="resolves to a different directory"):
        engine.update(
            [SourceConfig(name="docs", type="localFiles", base_url_or_path="")],
            collections_path=str(store),
            manifest_factory=lambda *args: pytest.fail("opened a retargeted source"),
        )


def test_the_guard_refuses_linked_locks(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / guard.LOCK_DIRECTORY).symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(CoreV2Error, match="lock directory .* is a symlink"):
        with guard.collection_guard(tmp_path / "c1"):
            pytest.fail("entered without a lock")


def test_collection_guard_uses_one_lock_for_first_creation_case_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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


def test_a_busy_guard_can_be_refused_instead_of_waited_for(tmp_path: Path) -> None:
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with guard.collection_guard(tmp_path / "docs"):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(30)
    try:
        with pytest.raises(BlockingIOError):
            with guard.collection_guard(tmp_path / "docs", blocking=False):
                pytest.fail("entered a held lock")
    finally:
        release.set()
    holder.join(30)
    with guard.collection_guard(tmp_path / "docs", blocking=False):
        # The holder re-enters: the scheduled worker calls ``engine.update`` inside.
        with guard.collection_guard(tmp_path / "docs"):
            pass


@pytest.mark.skipif(os.name != "posix", reason="Windows takes no publication lock")
def test_the_guard_is_never_requested_while_reading(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    with reading(tmp_path / "docs"):
        with pytest.raises(RuntimeError, match="while reading"):
            with guard.collection_guard(tmp_path / "docs", blocking=False):
                pytest.fail("entered in the wrong order")
