"""One trail over two collections, identical on the CLI and MCP (knowledge-graph/6)."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastmcp.tools.function_tool import FunctionTool
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.config import reload
from indexed.mcp.server import mcp
from tests.conftest import run_git
from tests.unit.indexed.core.trail_fixtures import World, issue, item, pull


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    reload()
    return home


def _store(home: Path) -> Path:
    return home / ".indexed/data/collections"


def _world(tmp_path, home, monkeypatch, *selected: str) -> tuple[World, str]:
    world = World(tmp_path, monkeypatch)
    world.store = _store(home)
    world.store.mkdir(parents=True)
    # Committed with the code: an untracked definition would make the tree dirty.
    _define(world.repo, *selected)
    sha = world.commit("Add lookup (#12)", {"a.py": "def lookup():\n    pass\n"})
    world.code()
    world.collection(
        "gh", [issue(7), pull(12, merge=sha, closes=(("o/r", 7),), files=("a.py",))]
    )
    return world, sha


def _define(root: Path, *names: str) -> None:
    entries = ", ".join(f'"{name}"' for name in names)
    (root / "indexed.toml").write_text(
        f"version = 1\n\n[collections]\nuse = [{entries}]\n"
    )


def _cli(*args: str) -> str:
    result = CliRunner().invoke(app, ["--simple-output", "index", *args])
    assert result.exit_code == 0, result.stdout + result.stderr
    return result.stdout


class _Context:
    """A client that reports ``root`` as its MCP root."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.is_background_task = False
        self._request_state: dict = {}

    @property
    def session(self) -> "_Context":
        return self

    async def list_roots(self) -> SimpleNamespace:
        return SimpleNamespace(roots=[SimpleNamespace(uri=self.root.as_uri())])


def _mcp(collection: str, target: str, root: Path) -> dict:
    tool = asyncio.run(mcp.get_tool("trail"))
    assert isinstance(tool, FunctionTool)
    return asyncio.run(tool.fn(collection, target, ctx=_Context(root)))


def test_cli_and_mcp_answer_the_same_trail(tmp_path, home, monkeypatch):
    world, sha = _world(tmp_path, home, monkeypatch, "code", "gh")
    monkeypatch.chdir(world.repo)

    payload = json.loads(_cli("trail", "code", "a.py:1", "--json"))

    assert payload == _mcp("code", "a.py:1", world.repo)
    relations = [(hop["from"], hop["relation"]) for hop in payload["hops"]]
    assert (item(12), "merged_as") in relations
    assert (item(12), "closes") in relations
    assert payload["start"]["head"] == sha
    assert "Issue 7" in _cli("trail", "code", "a.py:1")


def test_mcp_trail_uses_request_scope(tmp_path, home, monkeypatch):
    world, _ = _world(tmp_path, home, monkeypatch, "code")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _define(elsewhere, "code", "gh")
    monkeypatch.chdir(elsewhere)  # the server's directory must not set the scope

    narrow = _mcp("code", "a.py:1", world.repo)

    assert item(12) not in narrow["nodes"]
    assert "no_pr_recorded" in [gap["code"] for gap in narrow["gaps"]]
    assert _mcp("gh", "a.py:1", world.repo)["type"] == "CollectionOutsideScopeError"


def test_trail_from_a_search_reference(tmp_path, home, monkeypatch):
    from llama_index.core.embeddings import MockEmbedding

    monkeypatch.setenv("INDEXED__DEVELOPER__HISTORY", "true")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    reload()
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg/api.py").write_text(
        "def lookup():\n    return 1\n\n\ndef other():\n    return 2\n"
    )
    run_git(repo, "init", "-q", "-b", "main")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "Add api")
    monkeypatch.chdir(repo)

    with patch(
        "indexed.core.v2.embedding.local.build_embed_model",
        return_value=MockEmbedding(embed_dim=8),
    ):
        # A source below the repository root: the trail path stays repository-relative.
        _cli(
            *("create", "files", "--path", str(repo / "pkg"), "--collection", "code"),
            *("--checkout-index", "--no-cache"),
        )
        found = json.loads(_cli("search", "lookup", "-c", "code", "--json"))
        hit = found["documents"][0]["hits"][0]
        payload = json.loads(_cli("trail", "code", hit["ref"], "--json"))

    assert payload["start"]["path"] == "pkg/api.py"
    assert payload["start"]["line_start"] == hit["locator"]["start_line"]
    assert payload["start"]["line_end"] == hit["locator"]["end_line"]
    assert payload["hops"][0]["relation"] == "last_changed"


def test_cli_path_from_a_subdirectory(tmp_path, home, monkeypatch):
    world, _ = _world(tmp_path, home, monkeypatch, "code", "gh")
    (world.repo / "pkg").mkdir()
    monkeypatch.chdir(world.repo / "pkg")

    result = CliRunner().invoke(
        app, ["--simple-output", "index", "trail", "code", "../a.py:1", "--json"]
    )
    assert result.exit_code == 1
    missing = CliRunner().invoke(
        app, ["--simple-output", "index", "trail", "code", "b.py:1", "--json"]
    )
    assert "No such file" in json.loads(missing.stdout)["error"]
    assert json.loads(_cli("trail", "code", "a.py:1", "--json"))["hops"]
