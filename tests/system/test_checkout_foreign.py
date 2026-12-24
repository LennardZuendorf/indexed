"""Another repository reads a checkout-managed collection, read-only (#476 R2)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.utils.simple_output import reset_simple_output
from indexed.config.checkout_generations import lease_checkout
from indexed.config.errors import ConfigurationError
from indexed.config.storage import get_collections_path, get_global_root

pytestmark = pytest.mark.indexed

runner = CliRunner()
CODE = "probe-a"


@pytest.fixture(autouse=True)
def _isolated(isolated_home: Path, stub_v2_embedding):
    reset_simple_output()
    yield
    reset_simple_output()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Note\n\n{text}\n", encoding="utf-8")


def _commit(path: Path, definition: str) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    (path / "indexed.toml").write_text(definition, encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "seed")
    return path


def _declaring(name: str = CODE) -> str:
    return f'version = 2\n\n[sources.{name}]\ntype = "files"\npath = "docs"\n'


def _using(name: str = CODE) -> str:
    return f'version = 2\n\n[collections]\nuse = ["{name}"]\n'


def _cli(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    monkeypatch.chdir(cwd)
    reset_simple_output()
    result = runner.invoke(app, ["--log-level", "ERROR", *args])
    reset_simple_output()
    return result


def _out(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _json(monkeypatch, cwd: Path, *args: str) -> dict[str, Any]:
    result = _cli(monkeypatch, cwd, "--simple-output", *args)
    assert result.exit_code == 0, f"{_out(result)} {result.exception!r}"
    return json.loads(result.stdout)


def _ok(result) -> str:
    assert result.exit_code == 0, f"{_out(result)} {result.exception!r}"
    return _out(result)


def _collection() -> Path:
    return get_collections_path(get_global_root()) / CODE


def _bindings() -> str:
    return (_collection() / ".checkout-index" / "bindings.json").read_text("utf-8")


def _ids(payload: dict[str, Any]) -> set[str]:
    return {document["id"] for document in payload["documents"]}


@pytest.fixture
def owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "a"
    _write(repo / "docs" / "guide.md", "penguin migration survey")
    _commit(repo, _declaring())
    _ok(_cli(monkeypatch, repo, "init", "--skip-model"))
    return repo


@pytest.fixture
def other(tmp_path: Path) -> Path:
    repo = tmp_path / "b"
    repo.mkdir()
    return _commit(repo, _using())


def test_another_repository_searches_expands_and_inspects(owner, other, monkeypatch):
    _write(owner / "docs" / "unbuilt.md", "penguin added after the build")

    found = _json(monkeypatch, other, "search", "penguin")

    assert _ids(found) == {"guide.md"}
    assert not found.get("collection_errors")
    ref = found["documents"][0]["hits"][0]["ref"]
    expanded = _cli(monkeypatch, other, "expand", ref, "--json")
    assert "penguin migration survey" in _ok(expanded)
    shown = _json(monkeypatch, other, "inspect", CODE)
    assert shown["number_of_documents"] == 1
    assert [row["status"] for row in shown["checkouts"]] == ["read-only"]


def test_the_owners_latest_build_is_read(owner, other, tmp_path, monkeypatch):
    linked = tmp_path / "linked"
    _git(owner, "worktree", "add", "-q", str(linked))
    _write(linked / "docs" / "linked.md", "penguin from the linked worktree")
    with pytest.raises(ConfigurationError, match="unavailable"):
        with lease_checkout(linked, _collection()):
            pass
    _ok(_cli(monkeypatch, linked, "init", "--skip-model"))

    assert _ids(_json(monkeypatch, other, "search", "penguin")) == {
        "guide.md",
        "linked.md",
    }
    # Each worktree of the owner still answers from its own version only.
    assert _ids(_json(monkeypatch, owner, "search", "penguin")) == {"guide.md"}

    _write(owner / "docs" / "again.md", "penguin rebuilt in the first worktree")
    _ok(_cli(monkeypatch, owner, "index", "update", CODE))

    assert _ids(_json(monkeypatch, other, "search", "penguin")) == {
        "guide.md",
        "again.md",
    }


def test_a_directory_outside_git_reads_too(owner, tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "indexed.toml").write_text(_using(), encoding="utf-8")

    assert _ids(_json(monkeypatch, plain, "search", "penguin")) == {"guide.md"}


@pytest.mark.parametrize("args", [(), ("--all",)], ids=["scoped", "whole-store"])
def test_a_bulk_update_leaves_it_to_its_owner(owner, other, monkeypatch, args):
    _write(owner / "docs" / "unbuilt.md", "penguin added after the build")
    before = _bindings()

    result = _cli(monkeypatch, other, "--simple-output", "index", "update", *args)

    assert result.exit_code == 0, f"{_out(result)} {result.exception!r}"
    assert json.loads(result.stdout)["read_only"] == [CODE]
    assert f"indexed index update {CODE}" in result.stderr
    assert _bindings() == before
    assert "another repository" in _ok(
        _cli(monkeypatch, other, "index", "update", *args)
    )


def test_a_named_update_from_another_repository_is_refused(owner, other, monkeypatch):
    before = _bindings()

    result = _cli(monkeypatch, other, "index", "update", CODE)

    assert result.exit_code == 1 and "another repository" in _out(result)
    assert _bindings() == before


def test_a_repository_declaring_the_name_still_conflicts(owner, tmp_path, monkeypatch):
    clash = tmp_path / "clash"
    _write(clash / "docs" / "guide.md", "penguin elsewhere")
    _commit(clash, _declaring())
    before = _bindings()

    found = _cli(monkeypatch, clash, "--simple-output", "search", "penguin")
    built = _cli(monkeypatch, clash, "init", "--skip-model")
    updated = _cli(monkeypatch, clash, "index", "update")

    assert "different repository" in _out(found)
    assert "guide.md" not in found.stdout
    assert built.exit_code == 1 and "conflict" in _out(built)
    assert updated.exit_code == 1 and "different repository" in _out(updated)
    assert _bindings() == before


def test_live_tree_features_stay_with_the_owner(owner, other, monkeypatch):
    with pytest.raises(ConfigurationError, match="different repository"):
        with lease_checkout(other, _collection()):
            pass

    found = _json(monkeypatch, other, "search", "penguin", "--git-provenance")
    assert "git" not in found["documents"][0]
    filtered = _cli(
        monkeypatch,
        other,
        "--simple-output",
        "search",
        "penguin",
        "--changed-since",
        "HEAD",
    )
    assert CODE in json.dumps(json.loads(filtered.stdout)["collection_errors"])


def test_mcp_searches_and_expands_from_another_repository(owner, other, monkeypatch):
    from fastmcp import Client
    from mcp.types import Root
    from pydantic import FileUrl

    from indexed.mcp.server import mcp

    monkeypatch.chdir(other)

    async def drive() -> tuple[Any, Any, Any]:
        root = Root(uri=FileUrl(other.resolve().as_uri()), name="b")
        async with Client(mcp, roots=[root], mode="legacy") as client:
            found = (await client.call_tool("search", {"query": "penguin"})).data
            ref = found["documents"][0]["hits"][0]["ref"]
            one = await client.call_tool(
                "search_collection", {"collection": CODE, "query": "penguin"}
            )
            expanded = await client.call_tool("expand", {"reference": ref})
            return found, one.data, expanded.data

    found, one, expanded = asyncio.run(drive())

    assert _ids(found) == _ids(one) == {"guide.md"}
    assert "penguin migration survey" in json.dumps(expanded)


def test_watching_stays_with_the_owner(owner, other, monkeypatch):
    result = _cli(monkeypatch, other, "index", "watch", CODE)

    assert result.exit_code == 2 and "another repository" in _out(result)


def test_lsp_symbols_stay_with_the_owner(owner, other):
    from indexed.lsp.backend import KnowledgeBackend
    from indexed.lsp.server import LanguageServer

    def symbols(repo: Path) -> list[Any]:
        backend = KnowledgeBackend(
            str(_collection().parent), selected_names=[CODE], workspace=repo
        )
        return LanguageServer(backend)._workspace_symbol({"query": "penguin"})

    assert symbols(owner)
    assert symbols(other) == []
