"""Outline create and update through the engine facade, over a fake server."""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from indexed.config import ConfigService, reload as reload_config
from indexed.connectors.outline.connector import OutlineConnector
from indexed.connectors.outline.schema import OutlineConfig
from indexed.core import engine
from indexed.core.errors import IndexedError, UnsafeDeletionError
from indexed.protocols.models import SourceConfig
from tests.unit.indexed.connectors.outline._fake_outline import URL, FakeOutline

pytestmark = pytest.mark.connectors

CONFIG = SourceConfig.model_validate(
    {"name": "wiki", "type": "outline", "base_url_or_path": URL}
)


@pytest.fixture
def server() -> Generator[FakeOutline]:
    fake = FakeOutline("col-a", "col-b", "col-c")
    with fake.installed():
        yield fake


@pytest.fixture
def base(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OUTLINE_API_TOKEN", "token")
    return isolated_home / "collections"


def _create(base: Path, **config: Any) -> None:
    engine.create(
        [CONFIG],
        collections_path=str(base),
        connector_factory=lambda cfg: OutlineConnector(
            OutlineConfig(url=URL, **config)
        ),
    )


def _update(base: Path, **kwargs: Any) -> None:
    engine.update(
        [CONFIG],
        collections_path=str(base),
        manifest_factory=lambda manifest, path: OutlineConnector.from_manifest(
            manifest, ConfigService(), storage_path=path
        ),
        **kwargs,
    )


def _indexed(base: Path) -> set[str]:
    state = json.loads((base / "wiki" / "sync_state.json").read_text())
    return set(state["tokens"])


def test_update_fetches_changes_and_deletes_what_left(
    server: FakeOutline, base: Path
) -> None:
    for name in ("same", "edited", "deleted", "archived", "moved", "draft", "skipped"):
        server.add(name)
    server.add("other", "col-b")
    _create(base, collection_ids=["col-a", "col-b"])
    assert len(_indexed(base)) == 8

    server.edit("edited", "Entirely new words.")
    server.edit("skipped", "Edited while being listed.")
    server.hidden = {"skipped"}
    del server.docs["deleted"]
    server.docs["archived"]["archivedAt"] = "2026-03-01T00:00:00Z"
    server.docs["moved"]["collectionId"] = "col-c"
    server.docs["draft"]["publishedAt"] = None
    server.add("new")
    server.calls.clear()
    _update(base)

    assert _indexed(base) == {"same", "edited", "skipped", "other", "new"}
    # Fetched: the changed ones. Confirmed: the five candidates. Never "same".
    assert sorted(server.fetched()) == [
        "archived",
        "deleted",
        "draft",
        "edited",
        "moved",
        "new",
        "skipped",
    ]


def test_unchanged_source_fetches_nothing(server: FakeOutline, base: Path) -> None:
    server.add("d1")
    _create(base)
    server.calls.clear()
    _update(base)
    assert server.fetched() == []


def test_failed_listing_changes_no_file(server: FakeOutline, base: Path) -> None:
    server.add("d1")
    server.add("d2")
    _create(base)
    before = {p: p.read_bytes() for p in (base / "wiki").rglob("*") if p.is_file()}
    del server.docs["d2"]
    server.fail("documents.list", 403, {"error": "authorization_error"})
    with pytest.raises(Exception):
        _update(base)
    assert {p: p.read_bytes() for p in before} == before


def test_deleted_collection_is_refused_until_allowed(
    server: FakeOutline, base: Path
) -> None:
    server.add("d1", "col-a")
    server.add("d2", "col-b")
    _create(base, collection_ids=["col-a", "col-b"])
    server.collections = ["col-a"]
    server.docs["d2"]["deletedAt"] = "2026-03-01T00:00:00Z"
    with pytest.raises(UnsafeDeletionError):
        _update(base)
    assert _indexed(base) == {"d1", "d2"}
    _update(base, allow_deletions=True)
    assert _indexed(base) == {"d1"}


def test_lost_access_never_deletes(server: FakeOutline, base: Path) -> None:
    server.add("d1", "col-a")
    server.add("d2", "col-b")
    _create(base, collection_ids=["col-a", "col-b"])
    server.collections = ["col-a"]
    server.forbidden = {"d2"}
    _update(base, allow_deletions=True)
    assert _indexed(base) == {"d1", "d2"}


@pytest.mark.parametrize("source", ["env", "toml"])
def test_update_ignores_a_configured_selection_the_index_lacks(
    server: FakeOutline,
    base: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    server.add("d1", "col-a")
    server.add("d2", "col-b")
    _create(base)
    if source == "env":
        monkeypatch.setenv("INDEXED__SOURCES__OUTLINE__COLLECTION_IDS", '["col-a"]')
    else:
        ConfigService().set("sources.outline.collection_ids", ["col-a"])
    reload_config()
    bound = ConfigService().load_raw()["sources"]["outline"]["collection_ids"]
    # The conflict is real; an environment value stays an unparsed string.
    assert bound in (["col-a"], '["col-a"]')

    _update(base)

    assert _indexed(base) == {"d1", "d2"}
    manifest = json.loads((base / "wiki" / "manifest.json").read_text())
    assert manifest["reader"]["collectionIds"] is None


def test_create_fails_on_an_unknown_collection(server: FakeOutline, base: Path) -> None:
    server.add("d1")
    with pytest.raises(IndexedError, match="col-x"):
        _create(base, collection_ids=["col-a", "col-x"])
