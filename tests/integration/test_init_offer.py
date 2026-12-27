"""``indexed init`` offers to write the first ``indexed.toml`` (#476 slice 4)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
from click import unstyle
from typer.testing import CliRunner

from indexed.cli import init_definition, init_sources
from indexed.cli.app import app
from indexed.cli.utils.simple_output import reset_simple_output
from indexed.config.storage import get_collections_path, get_global_root
from indexed.config.workspace_selection import load_definition

pytestmark = pytest.mark.indexed

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated(isolated_home: Path, stub_v2_embedding):
    reset_simple_output()
    yield
    reset_simple_output()


def _repo(path: Path) -> Path:
    (path / ".git").mkdir(parents=True)
    (path / "guide.md").write_text("# penguin migration survey\n", encoding="utf-8")
    return path


def _init(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str, simple=False):
    monkeypatch.chdir(cwd)
    flags = ["--simple-output"] if simple else []
    return runner.invoke(
        app, [*flags, "--log-level", "ERROR", "init", "--skip-model", *args]
    )


def _terminal(monkeypatch: pytest.MonkeyPatch, answer: bool) -> list[str]:
    asked: list[str] = []

    def confirm(message: str, **kwargs: Any) -> bool:
        assert kwargs.get("default") is False
        asked.append(message)
        return answer

    monkeypatch.setattr(init_sources, "_interactive", lambda: True)
    monkeypatch.setattr(init_definition.prompts, "confirm", confirm)
    return asked


def _out(result) -> str:
    # Wrapping and error boxes must not break a phrase in two.
    text = unstyle(f"{result.stdout} {result.stderr}")  # CI forces colour
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", text).split())


def _ok(result) -> str:
    assert result.exit_code == 0, f"{_out(result)} {result.exception!r}"
    return _out(result)


def _built(name: str) -> bool:
    store = get_collections_path(get_global_root())
    return (store / name / "manifest.json").is_file()


def test_on_a_terminal_accepting_writes_and_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path / "acme-api")
    asked = _terminal(monkeypatch, True)

    out = _ok(_init(monkeypatch, repo))

    assert len(asked) == 1 and "indexed.toml" in asked[0]
    assert (repo / "indexed.toml").read_text("utf-8") == (
        'version = 2\n\n[sources.acme-api]\ntype = "files"\npath = "."\n'
    )
    assert _built("acme-api")
    assert "indexed index update" in out


def test_on_a_terminal_declining_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path / "acme-api")
    asked = _terminal(monkeypatch, False)

    _ok(_init(monkeypatch, repo))

    assert len(asked) == 1
    assert not (repo / "indexed.toml").exists()
    assert not _built("acme-api")


@pytest.mark.parametrize("simple", [False, True])
def test_without_a_terminal_nothing_is_asked_or_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, simple: bool
):
    repo = _repo(tmp_path / "acme-api")
    monkeypatch.setattr(
        init_definition.prompts, "confirm", lambda *a, **k: pytest.fail("asked")
    )

    _ok(_init(monkeypatch, repo, simple=simple))

    assert not (repo / "indexed.toml").exists()


@pytest.mark.parametrize("simple", [False, True])
def test_the_flag_writes_at_the_git_root_without_asking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, simple: bool
):
    repo = _repo(tmp_path / "acme-api")
    (repo / "src").mkdir()
    monkeypatch.setattr(
        init_definition.prompts, "confirm", lambda *a, **k: pytest.fail("asked")
    )

    result = _init(monkeypatch, repo / "src", "--write-definition", simple=simple)

    _ok(result)
    assert (repo / "indexed.toml").is_file()
    assert not (repo / "src" / "indexed.toml").exists()
    assert _built("acme-api")
    if simple:
        payload = json.loads(result.stdout)
        assert payload["sources"][0]["result"] == "built"


def test_skip_sources_asks_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = _repo(tmp_path / "acme-api")
    asked = _terminal(monkeypatch, True)

    _ok(_init(monkeypatch, repo, "--skip-sources"))

    assert asked == [] and not (repo / "indexed.toml").exists()


def test_skip_sources_with_the_flag_writes_but_does_not_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path / "acme-api")

    _ok(_init(monkeypatch, repo, "--skip-sources", "--write-definition"))

    assert (repo / "indexed.toml").is_file()
    assert not _built("acme-api")


@pytest.mark.parametrize("where", [".", "sub"])
def test_an_existing_definition_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
):
    repo = _repo(tmp_path / "acme-api")
    (repo / "sub").mkdir()
    text = '# mine\nversion = 2\n[sources.other]\ntype = "files"\npath = "."\n'
    (repo / "indexed.toml").write_text(text, encoding="utf-8")
    asked = _terminal(monkeypatch, True)

    out = _ok(_init(monkeypatch, repo / where, "--write-definition"))

    assert asked == []
    assert (repo / "indexed.toml").read_text("utf-8") == text
    assert "left it alone" in out
    assert _built("other")


@pytest.mark.parametrize("kind", ["directory", "dangling", "symlink-to-directory"])
def test_something_else_named_indexed_toml_is_not_clobbered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
):
    repo = _repo(tmp_path / "acme-api")
    target = repo / "indexed.toml"
    outside = tmp_path / "outside"
    if kind == "directory":
        target.mkdir()
    else:
        if kind == "symlink-to-directory":
            outside.mkdir()
        target.symlink_to(outside)
    asked = _terminal(monkeypatch, True)

    _ok(_init(monkeypatch, repo))
    result = _init(monkeypatch, repo, "--write-definition")

    assert asked == []
    assert result.exit_code != 0 and "not a file" in _out(result)
    assert target.is_dir() if kind == "directory" else target.is_symlink()
    assert not outside.is_file()


def test_a_file_that_appears_while_asking_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _repo(tmp_path / "acme-api")
    text = 'version = 2\n[sources.theirs]\ntype = "files"\npath = "."\n'
    _terminal(monkeypatch, True)

    def confirm(message: str, **kwargs: Any) -> bool:
        (repo / "indexed.toml").write_text(text, encoding="utf-8")
        return True

    monkeypatch.setattr(init_definition.prompts, "confirm", confirm)

    out = _ok(_init(monkeypatch, repo))

    assert (repo / "indexed.toml").read_text("utf-8") == text
    assert "left it alone" in out


def test_outside_a_repository_nothing_is_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    folder = tmp_path / "plain"
    folder.mkdir()
    asked = _terminal(monkeypatch, True)

    _ok(_init(monkeypatch, folder))
    result = _init(monkeypatch, folder, "--write-definition")

    assert asked == []
    assert result.exit_code != 0 and "Git repository" in _out(result)
    assert not (folder / "indexed.toml").exists()


@pytest.mark.parametrize("where", [".", "projects"])
def test_a_repository_at_home_is_not_offered_a_definition(
    monkeypatch: pytest.MonkeyPatch, where: str
):
    home = Path.home()
    (home / ".git").mkdir()
    (home / "projects").mkdir()
    asked = _terminal(monkeypatch, True)

    _ok(_init(monkeypatch, home / where))
    result = _init(monkeypatch, home / where, "--write-definition")

    assert asked == []
    assert result.exit_code != 0 and "home directory" in _out(result)
    assert not (home / "indexed.toml").exists()


@pytest.mark.parametrize(
    ("directory", "name"),
    [
        ("My App (v2).old", "My-App-v2-old"),
        ('a"b]\n[c', "a-b-c"),
        ("user:pw@host", "user-pw-host"),
        (".dotfiles", "dotfiles"),
        ("x.tmp-1", "x-tmp-1"),
        ("éé", "repository"),
        ("0123456789abcdef0123456789abcdef", "repo-0123456789abcdef0123456789abcdef"),
        ("a" * 200, "a" * 64),
    ],
)
def test_the_name_is_a_usable_collection_name(
    tmp_path: Path, directory: str, name: str
):
    repo = _repo(tmp_path / directory)

    init_definition.write_definition(repo)

    path = repo / "indexed.toml"
    assert list(tomllib.loads(path.read_text("utf-8"))["sources"]) == [name]
    assert load_definition(path).entries == (name,)
