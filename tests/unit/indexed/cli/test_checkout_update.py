"""``index update`` of a managed checkout compares with its generation."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest
from typer.testing import CliRunner, Result

from indexed.cli.app import app
from indexed.cli.utils import simple_output
from indexed.config import reload as reload_config
from indexed.config.checkout_generations import (
    generation_directory,
    resolve_checkout,
)

pytestmark = pytest.mark.unit

NAME = "code"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _note(repo: Path, name: str) -> None:
    (repo / name).write_text(f"# {name}\n\npenguin migration survey\n", "utf-8")


@pytest.fixture
def repo(tmp_path, monkeypatch, stub_v2_embedding):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "--initial-branch=main")
    _note(repo, "one.md")
    (repo / "indexed.toml").write_text(
        f'version = 2\n\n[sources.{NAME}]\ntype = "files"\npath = "."\n', "utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "one")
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    monkeypatch.chdir(repo)
    simple_output.reset_simple_output()
    reload_config()
    created = _cli(
        "index",
        "create",
        "files",
        "--path",
        str(repo),
        "--collection",
        NAME,
        "--checkout-index",
        "--include",
        ".*[.]md",
    )
    assert created.exit_code == 0, created.output
    yield repo
    reload_config()
    simple_output.reset_simple_output()


def _cli(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def _update(*args: str) -> dict:
    result = _cli("--simple-output", "index", "update", *args)
    return json.loads(result.stdout)


def test_human_update_compares_with_the_active_generation(repo):
    _note(repo, "two.md")
    _update(NAME)
    _note(repo, "three.md")
    (row,) = _update(NAME)["collections"]
    assert (row["documents"], row["documents_delta"]) == (3, 1)


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
def test_an_unreadable_checkout_fails_only_its_collection(
    repo, tmp_path, monkeypatch, error
):
    docs = tmp_path / "docs"
    docs.mkdir()
    _note(docs, "plain.md")
    _cli("index", "create", "files", "--path", str(docs), "--collection", "plain")
    (repo / "indexed.toml").unlink()

    def unreadable(*_args, **_kwargs):
        raise error("checkout metadata")

    monkeypatch.setattr("indexed.config.checkout_generations._snapshot", unreadable)
    payload = _update()
    assert payload["failed_collections"] == [NAME], payload
    assert [row["name"] for row in payload["collections"]] == ["plain"]


def test_a_missing_generation_manifest_fails_only_its_collection(repo, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    _note(docs, "plain.md")
    _cli("index", "create", "files", "--path", str(docs), "--collection", "plain")
    (collection,) = tmp_path.rglob(f"data/collections/{NAME}")
    ctx = resolve_checkout(repo, collection)
    (generation_directory(collection, ctx.generation) / "manifest.json").unlink()

    payload = _update("--all")
    assert payload["failed_collections"] == [NAME], payload
