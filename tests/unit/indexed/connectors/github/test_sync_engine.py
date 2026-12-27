"""GitHub partial sync end to end: ``engine.create``/``update`` over the wire."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from indexed.connectors.github.connector import GitHubConnector
from indexed.connectors.github.schema import GitHubConfig
from indexed.core import engine
from indexed.core.errors import UnsafeDeletionError
from indexed.core.v2 import ingestion
from indexed.core.v2.manifest import V2Manifest
from indexed.core.v2.stores import load_storage_context
from indexed.protocols import ConnectorRun
from indexed.protocols.models import SourceConfig
from tests.unit.indexed.core.v2._engine_helpers import mock_embedding

from ._fake_github import FakeGitHub

pytestmark = pytest.mark.unit

_CFG = SourceConfig.model_validate(
    {"name": "gh", "type": "github", "base_url_or_path": "mock"}
)


@pytest.fixture(autouse=True)
def _embedding() -> Generator[None]:
    with mock_embedding():
        yield


@pytest.fixture
def github() -> Generator[FakeGitHub]:
    with FakeGitHub("acme/api").installed() as fake:
        yield fake


def _connector() -> GitHubConnector:
    return GitHubConnector(
        GitHubConfig(
            repos=["acme/api"],
            project="acme/1",
            state="open",
            include_pull_requests=True,
            token="t",
        )
    )


def _create(path: Path) -> None:
    engine.create(
        [_CFG],
        engine="2",
        use_cache=False,
        collections_path=str(path),
        connector_factory=lambda cfg: _connector(),
    )


def _update(path: Path, github: FakeGitHub) -> list[str]:
    """Run an update; return the node ids it fetched."""
    github.fetched.clear()

    def run(manifest: Any, storage: str) -> Any:
        connector = _connector()
        return ConnectorRun(
            connector.reader, connector.converter, [], None, sync=connector.sync
        )

    engine.update([_CFG], engine="2", collections_path=str(path), manifest_factory=run)
    return list(github.fetched)


def _indexed(path: Path) -> dict[str, list[Any]]:
    manifest = V2Manifest.from_disk(
        ingestion._json_loads((path / "gh" / "manifest.json").read_text())
    )
    context = load_storage_context(path / "gh" / "storage", manifest)
    info = context.docstore.get_all_ref_doc_info() or {}
    return {
        doc_id: [context.docstore.get_node(n) for n in ref.node_ids]
        for doc_id, ref in info.items()
    }


def test_update_fetches_changes_and_deletes_only_the_confirmed(
    tmp_path: Path, github: FakeGitHub
) -> None:
    one = github.add("acme/api", 1)
    two = github.add("acme/api", 2, pr=True)
    closed = github.add("acme/api", 3)
    github.pin(closed)
    doomed = github.add("acme/api", 4)
    hidden = github.add("acme/api", 5)
    card = github.pin(one, fields={"Status": "Todo"})
    _create(tmp_path)
    assert set(_indexed(tmp_path)) == {f"acme/api#{n}" for n in (1, 2, 3, 4, 5)}

    assert _update(tmp_path, github) == []

    github.items[two]["updatedAt"] = "2026-02-01T00:00:00Z"
    assert _update(tmp_path, github) == [two]

    github.board[card]["fields"]["Status"] = "Done"
    assert _update(tmp_path, github) == [one]
    fields = _indexed(tmp_path)["acme/api#1"][0].metadata["projectFields"]
    assert fields == {"Status": "Done"}

    github.items[closed]["state"] = "CLOSED"  # still on the board
    github.items[two]["state"] = "CLOSED"  # filtered out
    github.delete(doomed)
    github.hidden.add(hidden)  # skipped by the listing, still there
    _update(tmp_path, github)
    assert set(_indexed(tmp_path)) == {f"acme/api#{n}" for n in (1, 3, 5)}


def test_a_vanished_repository_keeps_the_index(
    tmp_path: Path, github: FakeGitHub
) -> None:
    github.add("acme/api", 1)
    _create(tmp_path)
    del github.repos["acme/api"]
    github.items.clear()

    with pytest.raises(Exception) as refused:
        _update(tmp_path, github)

    assert isinstance(refused.value.__cause__ or refused.value, UnsafeDeletionError)
    assert set(_indexed(tmp_path)) == {"acme/api#1"}
