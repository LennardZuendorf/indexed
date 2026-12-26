"""Create and update a Jira collection over the mocked wire, engine and all."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from indexed.core import engine
from indexed.eval import connector_suite as suite
from indexed.eval.connector_wire import MockApis
from indexed.eval.runner import RunConfig
from indexed.eval.runtime_config import evaluation_config
from tests.unit.indexed.core.v2._engine_helpers import mock_embedding

pytestmark = pytest.mark.integration

CORPUS = Path(__file__).resolve().parents[2] / "eval" / "connectors" / "corpus"


def _storage(collection: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in (collection / "storage").iterdir()}


@pytest.mark.parametrize("source", ["jira", "jiraCloud"])
def test_update_applies_edits_and_deletions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    from indexed.cli.composition import make_manifest_factory
    from indexed.config import ConfigService

    for name in ("JIRA_TOKEN", "ATLASSIAN_EMAIL", "ATLASSIAN_TOKEN"):
        monkeypatch.setenv(name, "mock@harbor.example")
    ctx = SimpleNamespace(config_service=ConfigService())

    apis = MockApis(CORPUS)
    records = apis.records[source]
    configs = suite._source_configs([source])
    collection = tmp_path / source

    def update() -> None:
        engine.update(
            configs,
            collections_path=str(tmp_path),
            manifest_factory=make_manifest_factory(ctx),  # ty: ignore[invalid-argument-type]
        )

    with (
        evaluation_config(RunConfig(engine="2")),
        apis.installed(),
        mock_embedding(),
    ):
        engine.create(
            configs,
            engine="2",
            use_cache=False,
            collections_path=str(tmp_path),
            connector_factory=lambda cfg: suite.build_connector(source, CORPUS),
        )
        before = _storage(collection)
        update()
        unchanged = _storage(collection)

        deleted = records.pop(0)
        records[0] = replace(
            records[0],
            body="Entirely new words.",
            updated="2030-01-01T00:00:00.000+0000",
        )
        update()

    assert unchanged == before
    docstore = (collection / "storage" / "docstore.json").read_text()
    assert deleted.id not in docstore
    assert "Entirely new words." in docstore
    state = json.loads((collection / "sync_state.json").read_text())
    assert set(state["tokens"]) == {record.id for record in records}
