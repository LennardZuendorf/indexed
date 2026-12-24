"""A bare ``indexed index update`` follows the repository (#476 slice 5, R11)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.utils.simple_output import reset_simple_output
from indexed.config.storage import get_collections_path, get_global_root

pytestmark = pytest.mark.indexed

runner = CliRunner()

MINE = "acme-code"
THEIRS = "other-code"


@pytest.fixture(autouse=True)
def _isolated(isolated_home: Path, stub_v2_embedding):
    reset_simple_output()
    yield
    reset_simple_output()


def _documents(name: str) -> int:
    path = get_collections_path(get_global_root()) / name / "manifest.json"
    return json.loads(path.read_text("utf-8"))["numberOfDocuments"]


def _note(path: Path, text: str = "penguin migration survey") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Note\n\n{text}\n", encoding="utf-8")


def _define(repo: Path, name: str, extra: str = "") -> None:
    (repo / "indexed.toml").write_text(
        f'version = 2\n\n[sources.{name}]\ntype = "files"\npath = "."\n'
        f'exclude = ["indexed[.]toml"]\n{extra}',
        encoding="utf-8",
    )


def _cli(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    monkeypatch.chdir(cwd)
    reset_simple_output()
    return runner.invoke(app, ["--log-level", "ERROR", *args])


def _project(monkeypatch: pytest.MonkeyPatch, repo: Path, name: str) -> Path:
    _note(repo / "a.md")
    _define(repo, name)
    result = _cli(monkeypatch, repo, "init", "--skip-model")
    assert result.exit_code == 0, result.stdout + result.stderr
    return repo


@pytest.fixture
def projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    mine = _project(monkeypatch, tmp_path / "mine", MINE)
    theirs = _project(monkeypatch, tmp_path / "theirs", THEIRS)
    # Both sources change, so whatever gets updated shows it.
    _note(mine / "b.md", "tide tables")
    _note(theirs / "b.md", "lighthouse logs")
    return mine, theirs


def _update(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    return _cli(monkeypatch, cwd, "index", "update", *args)


def _payload(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    result = _cli(monkeypatch, cwd, "--simple-output", "index", "update", *args)
    payload: dict[str, Any] = json.loads(result.stdout)
    return result, payload


def _out(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def test_a_bare_update_leaves_the_other_project_untouched(projects, monkeypatch):
    mine, _ = projects

    result = _update(monkeypatch, mine)

    assert result.exit_code == 0, _out(result)
    assert (_documents(MINE), _documents(THEIRS)) == (2, 1)
    assert "1 other collection left alone" in _out(result)
    assert "--all" in _out(result)


def test_without_a_definition_everything_is_updated(projects, tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    result = _update(monkeypatch, elsewhere)

    assert result.exit_code == 0, _out(result)
    assert (_documents(MINE), _documents(THEIRS)) == (2, 2)
    assert "left alone" not in _out(result)


def test_all_refreshes_the_whole_store(projects, monkeypatch):
    mine, _ = projects

    result = _update(monkeypatch, mine, "--all")

    assert result.exit_code == 0, _out(result)
    assert (_documents(MINE), _documents(THEIRS)) == (2, 2)
    assert "left alone" not in _out(result)


def test_a_named_collection_is_updated_from_another_project(projects, monkeypatch):
    mine, _ = projects

    result = _update(monkeypatch, mine, THEIRS)

    assert result.exit_code == 0, _out(result)
    assert (_documents(MINE), _documents(THEIRS)) == (1, 2)


def test_a_used_collection_is_in_scope(projects, monkeypatch):
    mine, _ = projects
    _define(mine, MINE, f'\n[collections]\nuse = ["{THEIRS}"]\n')

    result, payload = _payload(monkeypatch, mine)

    assert result.exit_code == 0, _out(result)
    assert {c["name"] for c in payload["collections"]} == {MINE, THEIRS}
    assert "left_alone" not in payload and "missing_collections" not in payload


@pytest.mark.parametrize("name_args", [(MINE,), ("--collection", MINE)])
@pytest.mark.parametrize("simple", [True, False])
def test_all_with_a_name_is_an_error(projects, monkeypatch, name_args, simple):
    mine, _ = projects
    prefix = ("--simple-output",) if simple else ()

    result = _cli(monkeypatch, mine, *prefix, "index", "update", "--all", *name_args)

    assert result.exit_code == 1
    assert "--all" in _out(result)
    if simple:
        assert json.loads(result.stdout)["status"] == "error"
    assert (_documents(MINE), _documents(THEIRS)) == (1, 1)


def test_an_unbuilt_entry_is_reported_and_does_not_fail(projects, monkeypatch):
    mine, _ = projects
    _define(mine, MINE, '\n[collections]\nuse = ["acme-web"]\n')

    result = _update(monkeypatch, mine)

    assert result.exit_code == 0, _out(result)
    assert "acme-web" in _out(result) and "indexed init" in _out(result)
    assert _documents(MINE) == 2


@pytest.mark.parametrize("store", ["others", "empty"])
def test_nothing_in_scope_never_falls_back_to_the_store(
    projects, tmp_path, monkeypatch, store
):
    if store == "empty":
        monkeypatch.chdir(tmp_path)
        for name in (MINE, THEIRS):
            removed = _cli(monkeypatch, tmp_path, "index", "remove", name, "--force")
            assert removed.exit_code == 0, _out(removed)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _define(fresh, "fresh-code")

    result, payload = _payload(monkeypatch, fresh)
    human = _update(monkeypatch, fresh)

    assert result.exit_code == 0 and human.exit_code == 0, _out(result) + _out(human)
    assert payload["collections"] == []
    assert payload["missing_collections"] == ["fresh-code"]
    assert payload.get("left_alone", 0) == (2 if store == "others" else 0)
    assert "indexed init" in result.stderr
    assert "indexed init" in _out(human)
    if store == "others":
        assert (_documents(MINE), _documents(THEIRS)) == (1, 1)


def test_simple_output_counts_the_collections_left_alone(projects, monkeypatch):
    mine, _ = projects

    result, payload = _payload(monkeypatch, mine)

    assert result.exit_code == 0, _out(result)
    assert payload["status"] == "updated"
    assert [c["name"] for c in payload["collections"]] == [MINE]
    assert payload["left_alone"] == 1


def test_the_engine_flag_applies_after_scoping(projects, monkeypatch):
    mine, _ = projects

    result = _cli(monkeypatch, mine, "--engine", "v2", "index", "update")

    assert result.exit_code == 0, _out(result)
    assert (_documents(MINE), _documents(THEIRS)) == (2, 1)


def _git(repo: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run(["git", *identity, *args], cwd=repo, check=True)


def test_a_bare_update_leaves_another_repositorys_checkout_index_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repos = []
    for folder, name in (("mine", MINE), ("theirs", THEIRS)):
        repo = tmp_path / folder
        _note(repo / "a.md")
        _define(repo, name)
        _git(repo, "init", "-q")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "seed")
        assert _cli(monkeypatch, repo, "init", "--skip-model").exit_code == 0
        repos.append(repo)
    store = get_collections_path(get_global_root())
    assert (store / THEIRS / ".checkout-index").is_dir()
    _note(repos[0] / "b.md", "tide tables")

    result, payload = _payload(monkeypatch, repos[0])

    assert result.exit_code == 0, _out(result)
    assert [c["name"] for c in payload["collections"]] == [MINE]
    assert payload["left_alone"] == 1
