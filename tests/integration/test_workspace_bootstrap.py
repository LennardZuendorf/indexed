"""A committed ``indexed.toml`` declares a scope; it must not lock the store.

The defect: on a machine whose store does not yet hold the collections a
definition names, *every* command that could create them was refused before its
body ran. A fresh clone could not bootstrap its own scope without editing the
committed file.

What must hold instead:

1. A store command (``index inspect``) runs against the collections the store
   does hold, and names the entry it could not resolve — absence is data, never
   a lock and never silence.
2. ``index create`` can create a collection the definition already names, and
   *afterwards* the definition resolves strictly (the entry is no longer
   unresolved) — the bootstrap is one command, not a file edit.
3. A malformed definition still fails a store command: tolerance is about the
   store's contents, never about a file that cannot be read.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.config.collections_registry import CollectionRegistry
from indexed.config.storage import get_collections_path, get_global_root
from indexed.config.workspace_selection import load_selection
from tests.conftest import seed_v2_collection

pytestmark = pytest.mark.indexed

runner = CliRunner()

REAL = "bootstrap-real"
GHOST = "bootstrap-ghost"


@pytest.fixture(autouse=True)
def _clean_global_store():
    """Leave the session-scoped sandbox store as this module found it."""
    collections = get_collections_path(get_global_root())
    pre_existing = (
        {child.name for child in collections.iterdir()}
        if collections.is_dir()
        else set()
    )

    def clean() -> None:
        if collections.is_dir():
            for child in collections.iterdir():
                if child.name not in pre_existing:
                    shutil.rmtree(child, ignore_errors=True)

    clean()
    yield
    clean()


def _workspace(tmp_path: Path, use: list[str]) -> Path:
    """A Git worktree root carrying a definition that selects ``use``."""
    workspace = tmp_path / "repo"
    workspace.mkdir(parents=True)
    (workspace / ".git").mkdir()
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    entries = "\n".join(f'  "{entry}",' for entry in use)
    (workspace / "indexed.toml").write_text(
        f"version = 1\n\n[collections]\nuse = [\n{entries}\n]\n", encoding="utf-8"
    )
    return workspace


def _invoke(monkeypatch: pytest.MonkeyPatch, workspace: Path, args: list[str]):
    monkeypatch.chdir(workspace)
    return runner.invoke(app, ["--log-level", "ERROR", *args])


def _output(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def test_store_command_runs_when_the_definition_names_an_absent_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`index inspect` lists what the store serves and names the absent entry."""
    seed_v2_collection(
        get_collections_path(get_global_root()),
        REAL,
        documents=[{"id": "notes/a.md", "url": "file:///notes/a.md", "text": "needle"}],
    )
    workspace = _workspace(tmp_path, [REAL, GHOST])

    result = _invoke(monkeypatch, workspace, ["index", "inspect"])

    assert result.exit_code == 0, _output(result)
    assert REAL in result.stdout
    # Absence is reported, not swallowed: the user must learn why the scope is
    # narrower than the file says.
    assert GHOST in _output(result)


def test_create_bootstraps_the_collection_the_definition_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub_v2_embedding
):
    """The command that makes a collection exist is never refused for its absence."""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("# Note\n\nthe needle is here\n", encoding="utf-8")
    workspace = _workspace(tmp_path, [GHOST])
    collections_path = get_collections_path(get_global_root())

    result = _invoke(
        monkeypatch,
        workspace,
        [
            "index",
            "create",
            "files",
            "--collection",
            GHOST,
            "--path",
            str(corpus),
            "--no-cache",
        ],
    )

    assert result.exit_code == 0, _output(result)
    assert (collections_path / GHOST / "manifest.json").is_file()
    # It was already in the definition, so the "outside this repository's scope"
    # notice would be wrong here: the bootstrap put it in its own scope.
    assert "is not in '" not in _output(result)
    # Once created, resolution is strict again: nothing unresolved, name resolves.
    selection = load_selection(
        workspace,
        registry=CollectionRegistry(),
        collections_path=collections_path,
        strict=True,
    )
    assert selection is not None
    assert selection.unresolved == ()
    assert selection.names == (GHOST,)


def test_declared_and_used_collections_are_in_cli_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub_v2_embedding
):
    """A version 2 file scopes search; an unbuilt source is named, not dropped."""
    declared, used, unrelated = (
        "bootstrap-declared",
        "bootstrap-used",
        "bootstrap-other",
    )
    for name in (declared, used, unrelated):
        seed_v2_collection(
            get_collections_path(get_global_root()),
            name,
            documents=[{"id": f"{name}.md", "text": "penguin migration survey"}],
        )
    workspace = _workspace(tmp_path, [])
    definition = (
        f'version = 2\n\n[sources.{declared}]\ntype = "files"\npath = "."\n\n'
        f'[collections]\nuse = ["{used}"]\n'
    )
    (workspace / "indexed.toml").write_text(definition, encoding="utf-8")
    search = ["--simple-output", "search", "penguin migration survey"]

    result = _invoke(monkeypatch, workspace, search)

    assert result.exit_code == 0, _output(result)
    payload = json.loads(result.stdout)
    assert {doc["collection"] for doc in payload["documents"]} == {declared, used}
    assert [s["collection"] for s in payload["sources"]] == [declared, used]

    (workspace / "indexed.toml").write_text(
        definition + f'\n[sources.{GHOST}]\ntype = "files"\npath = "."\n',
        encoding="utf-8",
    )
    remedy = f"`indexed init`, which builds what [sources.{GHOST}] declares"

    result = _invoke(monkeypatch, workspace, search)

    assert result.exit_code == 0, _output(result)
    payload = json.loads(result.stdout)
    assert {doc["collection"] for doc in payload["documents"]} == {declared, used}
    sources = {s["collection"]: s for s in payload["sources"]}
    assert sources[GHOST]["status"] == "missing"
    assert remedy in sources[GHOST]["error"]

    result = _invoke(monkeypatch, workspace, ["init", "--skip-model"])

    # The missing source is built; the seeded one records no path, so it is not
    # provably this source and is left alone.
    assert result.exit_code == 1, _output(result)
    assert (get_collections_path(get_global_root()) / GHOST / "manifest.json").is_file()
    assert "conflict" in result.stdout


def test_malformed_definition_still_fails_a_store_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Tolerance is about the store's contents, never about an unreadable file."""
    workspace = tmp_path / "repo"
    workspace.mkdir(parents=True)
    (workspace / ".git").mkdir()
    (workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (workspace / "indexed.toml").write_text("version = 3\n", encoding="utf-8")

    result = _invoke(monkeypatch, workspace, ["index", "inspect"])

    assert result.exit_code != 0
    assert "unsupported version" in str(result.exception)
