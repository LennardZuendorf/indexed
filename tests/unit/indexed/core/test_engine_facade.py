"""Contracts at the v2 facade boundary."""

from pathlib import Path
from contextlib import contextmanager
import json

import pytest

from indexed.config.errors import ConfigurationError
from indexed.core import engine
from indexed.core.errors import CoreV2Error, EmptyQueryError, LegacyCollectionError
from indexed.protocols.models import SourceConfig
from indexed.utils.publish_lock import LOCK_DIRECTORY


def _write(base: Path, name: str, **fields: object) -> Path:
    collection = base / name
    collection.mkdir()
    manifest = collection / "manifest.json"
    manifest.write_text(json.dumps({"collectionName": name, **fields}))
    return manifest


def _source(name: str) -> SourceConfig:
    return SourceConfig(name=name, type="localFiles", base_url_or_path="")


@pytest.mark.parametrize("version", [{}, {"version": "1"}])
def test_legacy_inventory_search_and_mutation_refusal(tmp_path, version):
    manifest = _write(tmp_path, "legacy", **version)
    old_bytes = manifest.read_bytes()
    base = str(tmp_path)
    assert engine.status(collections_path=base)[0].engine_version == "1"
    assert engine.inspect(collections_path=base)[0].engine_version == "1"
    assert engine.collection_exists("legacy", base)
    result = engine.search("query", collections_path=base)
    assert "indexed index create" in result["legacy"]["error"]
    with pytest.raises(LegacyCollectionError, match="retired v1"):
        engine.create(
            [_source("legacy")],
            collections_path=base,
            force=True,
            connector_factory=lambda cfg: pytest.fail("opened a live source"),
        )
    with pytest.raises(LegacyCollectionError, match="retired v1"):
        engine.update(
            [_source("legacy")],
            collections_path=base,
            manifest_factory=lambda *args: pytest.fail("opened a live source"),
        )
    with pytest.raises(LegacyCollectionError, match="retired v1"):
        engine.clear(["legacy"], base)
    assert {path.name for path in tmp_path.iterdir()} <= {"legacy", LOCK_DIRECTORY}
    assert manifest.read_bytes() == old_bytes


def test_mixed_scope_searches_only_v2(tmp_path, seed_v2_collection, stub_v2_embedding):
    seed_v2_collection(tmp_path, "active", documents=[{"id": "p", "text": "query"}])
    _write(tmp_path, "legacy")
    _write(tmp_path, "future", version="99")
    _write(tmp_path, "legacy.v1-backup")
    _write(tmp_path, "other")
    configs = [_source(name) for name in ("active", "legacy", "future")]
    result = engine.search("query", configs, collections_path=str(tmp_path))
    assert set(result) == {"active", "legacy", "future"}
    assert result["active"]["scoreKind"] == "hybrid"
    assert "indexed index create" in result["legacy"]["error"]
    assert "unknown engine version" in result["future"]["error"]
    dense = engine.search(
        "query", configs, collections_path=str(tmp_path), ranking="dense"
    )
    assert dense["active"]["scoreKind"] == "cosine"


def test_explicit_empty_scope_cannot_widen(tmp_path, seed_v2_collection):
    seed_v2_collection(tmp_path, "active", documents=[{"id": "p", "text": "query"}])
    base = str(tmp_path)
    assert engine.search("query", [], collections_path=base) == {}
    assert engine.status([], collections_path=base) == []
    assert engine.inspect([], collections_path=base) == []
    assert engine.engine_descriptors([], collections_path=base) == []


@pytest.mark.parametrize("enabled", [True, False])
def test_shared_search_preserves_partition_and_fallback(tmp_path, monkeypatch, enabled):
    from indexed.cli.composition import register_app_config
    from indexed.config import get_config
    from indexed.core import runtime_search
    from indexed.core.v2 import services

    monkeypatch.setenv("INDEXED__RUNTIME__ENABLED", str(enabled))
    register_app_config(get_config())
    _write(tmp_path, "legacy")
    _write(tmp_path, "current", version="2")
    calls = []

    def remote(root, model, query, **options):
        assert root == tmp_path
        assert model == "sentence-transformers/all-MiniLM-L6-v2"
        assert [c.name for c in options["configs"]] == ["current"]
        calls.append(("remote", query, options))
        return None

    def local(query, **options):
        calls.append(("local", query, options))
        return {"current": {"documents": []}}

    monkeypatch.setattr(runtime_search, "try_search", remote)
    monkeypatch.setattr(services, "search", local)
    result = engine.search("needle", collections_path=str(tmp_path), shared=True)
    assert "error" in result["legacy"]
    assert result["current"] == {"documents": []}
    assert [c[0] for c in calls] == (["remote", "local"] if enabled else ["local"])
    assert calls[0][1:] == calls[-1][1:]
    calls.clear()
    engine.search("needle", collections_path=str(tmp_path))
    assert [c[0] for c in calls] == ["local"]


def test_snapshot_search_and_inventory_leave_unverified_source_unread(
    tmp_path, seed_v2_collection, stub_v2_embedding, monkeypatch
):
    collection = seed_v2_collection(
        tmp_path, "snapshot", documents=[{"id": "p", "text": "query"}]
    )
    manifest = collection / "manifest.json"
    raw = json.loads(manifest.read_text())
    raw["legacyMigration"] = {"liveScope": False}
    manifest.write_text(json.dumps(raw))
    _write(tmp_path, "legacy")

    def deny(*args, **kwargs):
        pytest.fail("read an unverified source")

    monkeypatch.setattr("indexed.core.v2.retrieval._git_context", deny)
    monkeypatch.setattr("indexed.utils.freshness.evaluate", deny)
    base = str(tmp_path)
    result = engine.search(
        "query", collections_path=base, git_provenance=True, include_freshness=True
    )
    assert result["snapshot"]["results"]
    assert result["snapshot"]["freshness"]["reason"] == "unverified-source-scope"
    assert {row.name for row in engine.inspect(collections_path=base)} == {
        "legacy",
        "snapshot",
    }


def test_ambiguous_path_and_symlink_are_never_replaced(tmp_path):
    broken = _write(tmp_path, "broken", version="2")
    link = tmp_path / "linked"
    link.symlink_to(broken.parent, target_is_directory=True)
    for name in ("broken", "linked"):
        with pytest.raises(CoreV2Error):
            engine.preflight_create(name, str(tmp_path))
    assert broken.exists()
    assert link.is_symlink()


@pytest.mark.parametrize("version", [None, "2"])
def test_create_preflight_preserves_a_stranded_owner(tmp_path, version):
    from tests.unit.indexed.core.test_recovery import dead_pid, make_generation

    strand = tmp_path / f"existing.trash-{dead_pid()}"
    make_generation(strand, payload="original", version=version)
    before = (strand / "manifest.json").read_bytes()

    with pytest.raises(CoreV2Error, match="stranded generation"):
        engine.preflight_create("existing", str(tmp_path))
    with pytest.raises(CoreV2Error, match="stranded generation"):
        engine.create(
            [_source("existing")],
            collections_path=str(tmp_path),
            connector_factory=lambda cfg: pytest.fail("opened a live source"),
        )

    assert list(tmp_path.iterdir()) == [strand]
    assert (strand / "manifest.json").read_bytes() == before
    assert (strand / "payload.txt").read_text() == "original"
    if version == "2":
        assert engine._existing_collection_names(tmp_path) == ["existing"]
        assert (tmp_path / "existing" / "payload.txt").read_text() == "original"


def test_create_rechecks_stranded_ownership_inside_lock(tmp_path, monkeypatch):
    from tests.unit.indexed.core.test_recovery import dead_pid, make_generation

    guard = engine.collection_guard
    strand = tmp_path / f"existing.trash-{dead_pid()}"

    @contextmanager
    def owner_appears(*paths):
        make_generation(strand, payload="original")
        with guard(*paths):
            yield

    monkeypatch.setattr(engine, "collection_guard", owner_appears)
    with pytest.raises(CoreV2Error, match="stranded generation"):
        engine.create(
            [_source("existing")],
            collections_path=str(tmp_path),
            connector_factory=lambda cfg: pytest.fail("opened a live source"),
        )

    assert not (tmp_path / "existing").exists()
    assert (strand / "payload.txt").read_text() == "original"


def test_v1_selector_rejected_even_without_existing_data(tmp_path):
    with pytest.raises(ConfigurationError, match="retired"):
        engine.search("query", collections_path=str(tmp_path), engine="1")


def test_blank_query_fails_before_discovery(tmp_path):
    with pytest.raises(EmptyQueryError):
        engine.search(" ", collections_path=str(tmp_path))
