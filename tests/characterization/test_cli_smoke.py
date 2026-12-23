"""CLI search smoke test against a real persisted collection."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from tests.conftest import model_available

runner = CliRunner()

COLLECTION_NAME = "smoke-collection"
pytestmark = pytest.mark.skipif(
    not model_available(), reason="Embedding model not cached"
)


@pytest.fixture
def smoke_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build_collection
) -> Path:
    monkeypatch.chdir(tmp_path)
    from indexed.config import ensure_storage_dirs, get_local_root

    local_root = get_local_root(tmp_path)
    ensure_storage_dirs(local_root, is_local=True)
    collections_dir = local_root / "data" / "collections"

    source_dir = tmp_path / "docs"
    source_dir.mkdir()
    (source_dir / "alpha.txt").write_text(
        "Semantic search finds documents by meaning, not keywords."
    )
    (source_dir / "beta.txt").write_text(
        "This note also discusses semantic search and vector indexing."
    )

    from indexed.connectors.files.connector import FileSystemConnector

    connector = FileSystemConnector(path=str(source_dir), include_patterns=["*.txt"])
    build_collection(
        collections_dir, COLLECTION_NAME, connector.reader, connector.converter
    )
    return tmp_path


def test_cli_search_smoke(smoke_workspace: Path) -> None:
    del smoke_workspace
    result = runner.invoke(
        app,
        [
            "--local",
            "--simple-output",
            "--log-level",
            "ERROR",
            "search",
            "semantic search",
            "--collection",
            COLLECTION_NAME,
            "--limit",
            "3",
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["schema"] == "indexed.search/1"
    assert payload["query"] == "semantic search"
    assert len(payload["collections"]) >= 1
    assert payload["counts"]["hits"] >= 1
    assert len(payload["documents"]) >= 1
