"""Envelope counts of a managed checkout collection come from its generation."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest
from typer.testing import CliRunner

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
    created = _run(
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
    assert created["documents"] == 1
    yield repo
    reload_config()
    simple_output.reset_simple_output()


def _run(*args: str) -> dict:
    result = CliRunner().invoke(app, ["--output", "json", *args])
    document = json.loads(result.stdout)
    assert document["ok"], result.stdout + result.stderr
    (entry,) = document["data"]["collections"]
    return entry


def _inspected() -> dict:
    result = CliRunner().invoke(app, ["--output", "json", "index", "inspect", NAME])
    (entry,) = json.loads(result.stdout)["data"]["collections"]
    return entry


def _counts(entry: dict, delta: int) -> None:
    now = _inspected()
    assert entry["documents"] == now["number_of_documents"]
    assert entry["chunks"] == now["number_of_chunks"]
    assert entry["deltas"]["documents"] == delta
    assert entry["size_bytes"] == now["disk_size_bytes"]


@pytest.mark.parametrize(
    "command", [("update", NAME), ("watch", NAME, "--once")], ids=["update", "watch"]
)
def test_counts_and_deltas_follow_the_active_generation(repo, command):
    for documents, name in ((2, "two.md"), (3, "three.md")):
        _note(repo, name)
        entry = _run("index", *command)
        assert entry["documents"] == documents
        _counts(entry, 1)


def test_a_new_worktree_starts_from_nothing(repo, tmp_path, monkeypatch):
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "topic", str(linked))
    monkeypatch.chdir(linked)
    entry = _run("index", "update", NAME)
    assert entry["documents"] == 1
    _counts(entry, 1)


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
def test_an_unreadable_checkout_fails_only_its_collection(
    repo, tmp_path, monkeypatch, error
):
    docs = tmp_path / "docs"
    docs.mkdir()
    _note(docs, "plain.md")
    _run("index", "create", "files", "--path", str(docs), "--collection", "plain")
    (repo / "indexed.toml").unlink()

    def unreadable(*_args, **_kwargs):
        raise error("checkout metadata")

    monkeypatch.setattr("indexed.config.checkout_generations._snapshot", unreadable)
    result = CliRunner().invoke(app, ["--output", "json", "index", "update"])
    document = json.loads(result.stdout)
    statuses = {c["name"]: c["status"] for c in document["data"]["collections"]}
    assert statuses == {NAME: "failed", "plain": "updated"}, result.stdout
    assert result.exit_code == 1


def test_a_missing_generation_manifest_fails_only_its_collection(repo, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    _note(docs, "plain.md")
    _run("index", "create", "files", "--path", str(docs), "--collection", "plain")
    (collection,) = tmp_path.rglob(f"data/collections/{NAME}")
    ctx = resolve_checkout(repo, collection)
    (generation_directory(collection, ctx.generation) / "manifest.json").unlink()

    result = CliRunner().invoke(app, ["--output", "json", "index", "update", "--all"])
    document = json.loads(result.stdout)
    statuses = {c["name"]: c["status"] for c in document["data"]["collections"]}
    assert statuses == {NAME: "failed", "plain": "updated"}, result.stdout
    assert result.exit_code == 1


def test_search_details_follow_the_active_generation(repo):
    _note(repo, "two.md")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "two")
    _run("index", "update", NAME)
    (collection,) = repo.parent.rglob(f"data/collections/{NAME}")
    ctx = resolve_checkout(repo, collection)
    manifest = generation_directory(collection, ctx.generation) / "manifest.json"

    result = CliRunner().invoke(
        app, ["--output", "json", "index", "search", "penguin", "-c", NAME]
    )
    details = json.loads(result.stdout)["data"]["collection_details"][NAME]

    assert details["updated_time"] == json.loads(manifest.read_bytes())["updatedTime"]
    assert details["freshness"]["status"] == "fresh", details


@pytest.mark.parametrize("failure", ["error", "empty"])
def test_search_details_fall_back_to_the_logical_collection(repo, monkeypatch, failure):
    from indexed.cli.knowledge.commands.search_envelope import _collection_details
    from indexed.core import engine

    (collection,) = repo.parent.rglob(f"data/collections/{NAME}")
    logical = json.loads((collection / "manifest.json").read_bytes())
    real = engine.status

    def status(names, *, collections_path, **kwargs):
        if collections_path == str(collection.parent):
            return real(names, collections_path=collections_path, **kwargs)
        if failure == "error":
            raise OSError("generation unreadable")
        return []

    monkeypatch.setattr(engine, "status", status)
    details = _collection_details([NAME], str(collection.parent), None)

    assert details[NAME]["updated_time"] == logical["updatedTime"]
