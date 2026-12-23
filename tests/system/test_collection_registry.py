"""System tests: two repositories share one collection of the global store (#346).

Real collections, real embeddings, CLI-driven — the same path a user takes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from tests.conftest import model_available, write_registry

runner = CliRunner()

pytestmark = pytest.mark.skipif(
    not model_available(),
    reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
)

COLLECTION = "shared-docs"
NEEDLE_QUERY = "penguin migration antarctic coastline"


def _run(monkeypatch: pytest.MonkeyPatch, workspace: Path, *args: str):
    """Invoke the CLI from inside ``workspace`` and require success."""
    workspace.mkdir(exist_ok=True)
    monkeypatch.chdir(workspace)
    result = runner.invoke(app, ["--simple-output", "--log-level", "ERROR", *args])
    assert result.exit_code == 0, f"{args}:\n{result.stdout}\n{result.stderr}"
    return result


def _found(result) -> list[tuple[str, str]]:
    documents = json.loads(result.stdout)["documents"]
    return [(doc["collection"], doc["id"]) for doc in documents]


def test_repositories_share_one_collection(
    tmp_path: Path,
    isolated_home: Path,
    files_corpus: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A name, an id an older indexed wrote, and an old pointer all resolve."""
    root = isolated_home / ".indexed"
    collections = root / "data" / "collections"
    create = ("index", "create", "files", "--path", str(files_corpus))
    for name in (COLLECTION, "unrelated"):
        _run(monkeypatch, tmp_path / "owner", *create, "--collection", name)
    record_id = write_registry(root, COLLECTION)[COLLECTION]
    search = ("index", "search", NEEDLE_QUERY, "--limit", "1")

    for version, entry in ((1, COLLECTION), (1, record_id), (2, record_id)):
        workspace = tmp_path / f"by-{version}-{entry}"
        workspace.mkdir()
        definition = f'version = {version}\n[collections]\nuse = ["{entry}"]\n'
        (workspace / "indexed.toml").write_text(definition)

        result = _run(monkeypatch, workspace, *search)

        assert _found(result) == [(COLLECTION, "needle.txt")], result.stdout
        assert [path.name for path in workspace.iterdir()] == ["indexed.toml"]

    pointed = tmp_path / "pointed"
    (pointed / ".indexed").mkdir(parents=True)
    payload = {
        "version": "1",
        "collections_root": str(collections),
        "collections": {COLLECTION: record_id},
    }
    (pointed / ".indexed" / "collections.json").write_text(json.dumps(payload))
    found = _found(_run(monkeypatch, pointed, *search, "--collection", COLLECTION))
    assert found == [(COLLECTION, "needle.txt")]
    assert {path.parent.name for path in collections.glob("*/manifest.json")} == {
        COLLECTION,
        "unrelated",
    }
