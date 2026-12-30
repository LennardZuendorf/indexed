"""Setting up ``indexed.toml`` interactively: ``init`` and the offer after ``create``."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import pytest
import typer
from click import unstyle
from typer.testing import CliRunner

from indexed.cli import init_setup, init_sources
from indexed.cli.app import app
from indexed.cli.utils import prompts
from indexed.cli.utils.simple_output import reset_simple_output
from indexed.config.source_declarations import SOURCE_KEYS
from indexed.config.storage import get_collections_path, get_global_root
from indexed.config.workspace_selection import load_definition
from tests.conftest import seed_v2_collection

pytestmark = pytest.mark.indexed

runner = CliRunner()

SETUP = "Set up a search config here?"


@pytest.fixture(autouse=True)
def _isolated(isolated_home: Path, stub_v2_embedding, monkeypatch):
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    reset_simple_output()
    yield
    reset_simple_output()


def _store() -> Path:
    return get_collections_path(get_global_root())


def _built(name: str) -> bool:
    return (_store() / name / "manifest.json").is_file()


def _repo(path: Path, *, git: bool = True) -> Path:
    path.mkdir(parents=True)
    if git:
        (path / ".git").mkdir()
        (path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (path / "docs").mkdir()
    (path / "docs" / "guide.md").write_text("# penguins\n", encoding="utf-8")
    return path


class Script:
    """Answers by message fragment, in order; records what was asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *answers: tuple[str, Any]):
        self.answers = list(answers)
        self.asked: list[tuple[str, str, Any]] = []
        monkeypatch.setattr(init_sources, "_interactive", lambda: True)
        for kind in ("select", "checkbox", "text", "confirm", "secret"):
            monkeypatch.setattr(prompts, kind, self._fake(kind))

    def _fake(self, kind: str):
        def ask(message: str, *args: Any, **kwargs: Any) -> Any:
            assert self.answers, f"unexpected {kind}: {message}"
            expected, answer = self.answers.pop(0)
            assert expected in message, f"asked {message!r}, expected {expected!r}"
            self.asked.append((kind, message, (args, kwargs)))
            if isinstance(answer, BaseException):
                raise answer
            return answer() if callable(answer) else answer

        return ask

    def messages(self) -> list[str]:
        return [message for _, message, _ in self.asked]


def _files(name: str, path: str = ".") -> list[tuple[str, Any]]:
    return [
        ("Source type", "files"),
        ("relative to", path),
        ("Include", ""),
        ("Exclude", ""),
        ("gitignore", True),
        ("Collection name", name),
    ]


def _cli(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    monkeypatch.chdir(cwd)
    return runner.invoke(app, ["--log-level", "ERROR", *args])


def _init(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str):
    return _cli(monkeypatch, cwd, "init", "--skip-model", *args)


def _create(monkeypatch: pytest.MonkeyPatch, cwd: Path, *args: str, root=()):
    return _cli(
        monkeypatch,
        cwd,
        *root,
        "index",
        "create",
        "files",
        "--path",
        str(cwd / "docs"),
        "--collection",
        "acme-docs",
        *args,
    )


def _out(result) -> str:
    return " ".join(unstyle(f"{result.stdout} {result.stderr}").split())


def _ok(result) -> str:
    assert result.exit_code == 0, f"{_out(result)} {result.exception!r}"
    return _out(result)


def _toml(repo: Path) -> dict[str, Any]:
    load_definition(repo / "indexed.toml")
    return tomllib.loads((repo / "indexed.toml").read_text("utf-8"))


# --- init --------------------------------------------------------------------


def test_picks_existing_collections_and_declares_new_sources(tmp_path, monkeypatch):
    seed_v2_collection(_store(), "other-wiki", documents=[])
    repo = _repo(tmp_path / "acme")
    script = Script(
        monkeypatch,
        (SETUP, True),
        ("existing collections", ["other-wiki"]),
        ("Add a new source", True),
        *_files("acme-code"),
        ("Add a new source", True),
        *_files("acme.docs", "docs"),
        ("Add a new source", False),
        ("Create", True),
    )

    _ok(_init(monkeypatch, repo / "docs"))

    assert not script.answers
    assert _toml(repo) == {
        "version": 2,
        "sources": {
            "acme-code": {"type": "files", "path": "."},
            "acme.docs": {"type": "files", "path": "docs"},
        },
        "collections": {"use": ["other-wiki"]},
    }
    assert _built("acme-code") and _built("acme.docs")
    assert script.asked[0][2][1]["default"] is False
    assert "cover only what the file lists" in script.asked[0][1]


@pytest.mark.parametrize(
    "answers",
    [
        [(SETUP, False)],
        [(SETUP, True), ("Add a new source", False)],
        [(SETUP, True), ("Add a new source", True), *_files("acme-code"),
         ("Add a new source", False), ("Create", False)],
    ],
    ids=["declined", "nothing-chosen", "review-declined"],
)  # fmt: skip
def test_writes_nothing(tmp_path, monkeypatch, answers):
    repo = _repo(tmp_path / "acme")
    script = Script(monkeypatch, *answers)

    _ok(_init(monkeypatch, repo))

    assert not script.answers
    assert not (repo / "indexed.toml").exists()
    assert not _built("acme-code")


def test_an_empty_checkbox_selection_is_allowed(tmp_path, monkeypatch):
    seed_v2_collection(_store(), "other-wiki", documents=[])
    repo = _repo(tmp_path / "acme")
    script = Script(
        monkeypatch,
        (SETUP, True),
        ("existing collections", []),
        ("Add a new source", True),
        *_files("acme-code"),
        ("Add a new source", False),
        ("Create", True),
    )

    _ok(_init(monkeypatch, repo))

    assert script.asked[1][2][1]["required"] is False
    assert "collections" not in _toml(repo)


@pytest.mark.parametrize("stop", [1, 4, 9])
def test_ctrl_c_writes_nothing(tmp_path, monkeypatch, stop):
    repo = _repo(tmp_path / "acme")
    answers = [
        (SETUP, True),
        ("Add a new source", True),
        *_files("acme-code"),
        ("Add a new source", False),
        ("Create", True),
    ]
    answers[stop] = (answers[stop][0], typer.Exit(130))
    Script(monkeypatch, *answers[: stop + 1])

    result = _init(monkeypatch, repo)

    assert result.exit_code == 130
    assert not (repo / "indexed.toml").exists()


def test_bad_paths_and_names_are_asked_again(tmp_path, monkeypatch):
    seed_v2_collection(_store(), "other-wiki", documents=[])
    seed_v2_collection(_store(), "taken", documents=[])
    repo = _repo(tmp_path / "acme")
    script = Script(
        monkeypatch,
        (SETUP, True),
        ("existing collections", ["other-wiki"]),
        ("Add a new source", True),
        ("Source type", "files"),
        ("relative to", "../elsewhere"),
        ("relative to", str(repo / "docs")),
        ("relative to", "missing"),
        ("relative to", "docs"),
        ("Include", ""),
        ("Exclude", ""),
        ("gitignore", False),
        ("Collection name", "other-wiki"),  # listed under `use`
        ("Collection name", "taken"),  # built from somewhere else
        ("Collection name", "a/b"),
        ("Collection name", "0" * 32),
        ("Collection name", "u:p@host"),
        ("Collection name", "acme-docs"),
        ("Add a new source", True),
        ("Source type", "files"),
        ("relative to", ""),
        ("Include", ""),
        ("Exclude", ""),
        ("gitignore", True),
        ("Collection name", "acme-docs"),  # declared a moment ago
        ("Collection name", "acme-code"),
        ("Add a new source", False),
        ("Create", True),
    )

    out = _ok(_init(monkeypatch, repo))

    assert not script.answers
    assert "u:p@host" not in out
    assert _toml(repo)["sources"] == {
        "acme-docs": {"type": "files", "path": "docs", "respect_gitignore": False},
        "acme-code": {"type": "files", "path": "."},
    }


def test_credentials_never_reach_the_file(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "acme")
    script = Script(
        monkeypatch,
        (SETUP, True),
        ("Add a new source", True),
        ("Source type", "github"),
        ("Repositories", "acme/api, acme/web"),
        ("URL", "https://me:s3cret@github.acme.dev"),
        ("URL", ""),
        ("Collection name", "acme-issues"),
        ("Add a new source", False),
        ("Create", True),
    )

    result = _init(monkeypatch, repo)

    assert not script.answers
    assert result.exit_code == 1  # no token: the build fails as for a written file
    assert "GITHUB_TOKEN" in _out(result)
    assert "s3cret" not in _out(result)
    assert _toml(repo)["sources"] == {
        "acme-issues": {"type": "github", "repos": ["acme/api", "acme/web"]}
    }


def test_every_toml_key_is_asked_for():
    asked = {
        kind: {f.key for f in fields} for kind, fields in init_setup.FIELDS.items()
    }

    assert asked == {
        kind: (required | optional) - {"database_filters"}
        for kind, (required, optional) in SOURCE_KEYS.items()
    }


@pytest.mark.parametrize("kind", sorted(SOURCE_KEYS))
def test_each_type_renders_a_file_the_parser_accepts(tmp_path, monkeypatch, kind):
    samples = {
        "path": ".", "include": "*.md, *.txt", "exclude": "", "repos": "acme/api",
        "query": "project = A", "pages": "", "databases": "abc", "channels": "#general",
        "max_age_days": "30", "max_threads": "", "respect_gitignore": True,
        "include_files": True, "url": "https://acme.atlassian.net",
    }  # fmt: skip
    repo = _repo(tmp_path / "acme")
    fields = init_setup.FIELDS[kind]
    script = Script(
        monkeypatch,
        (SETUP, True),
        ("Add a new source", True),
        ("Source type", kind),
        *[(field.label.split("{")[0], samples[field.key]) for field in fields],
        ("Collection name", "acme"),
        ("Add a new source", False),
        ("Create", True),
    )

    _ok(_no_build(monkeypatch, repo))

    assert not script.answers
    assert _toml(repo)["sources"]["acme"]["type"] == kind


def _no_build(monkeypatch, repo):
    from indexed.cli import init as init_module

    monkeypatch.setattr(
        init_module, "build_sources", lambda *a, **k: init_sources.SourcesOutcome()
    )
    return _init(monkeypatch, repo)


def test_outside_git_the_current_folder_gets_the_file(tmp_path, monkeypatch):
    folder = _repo(tmp_path / "plain", git=False)
    Script(
        monkeypatch,
        (SETUP, True),
        ("Add a new source", True),
        *_files("plain"),
        ("Add a new source", False),
        ("Create", True),
    )

    _ok(_init(monkeypatch, folder))

    assert _toml(folder)["sources"]["plain"]["path"] == "."
    assert _built("plain")


@pytest.mark.parametrize(
    "where", ["home", "above-home", "git-home", "local-flag", "local-config",
              "local-config-at-root", "pointer", "simple", "json", "skip-sources",
              "directory-named-toml"],
)  # fmt: skip
def test_is_not_offered(tmp_path, monkeypatch, where):
    repo = _repo(tmp_path / "acme")
    cwd, root_flags, init_flags = repo, [], []
    if where == "home":
        cwd = Path.home()
    elif where == "above-home":
        cwd = Path.home().parent
    elif where == "git-home":
        (Path.home() / ".git").mkdir()
        (Path.home() / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        cwd = Path.home() / "sub"
        cwd.mkdir()
    elif where == "local-flag":
        root_flags = ["--local"]
    elif where.startswith("local-config"):
        (repo / ".indexed").mkdir()
        (repo / ".indexed" / "config.toml").touch()
        if where.endswith("root"):
            cwd = repo / "docs"
    elif where == "pointer":
        (repo / ".indexed").mkdir()
        shared = tmp_path / "shared"
        shared.mkdir()
        from indexed.config.collections_registry import WorkspacePointers

        pointer = WorkspacePointers(repo).path
        pointer.write_text(
            json.dumps({"version": "1", "collections_root": str(shared)}), "utf-8"
        )
    elif where == "simple":
        root_flags = ["--simple-output"]
    elif where == "json":
        root_flags = ["--output", "json"]
    elif where == "skip-sources":
        init_flags = ["--skip-sources"]
    elif where == "directory-named-toml":
        (repo / "indexed.toml").mkdir()
    script = Script(monkeypatch)

    _ok(_cli(monkeypatch, cwd, *root_flags, "init", "--skip-model", *init_flags))

    assert script.asked == []


def test_a_file_that_appears_while_asking_is_not_overwritten(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "acme")
    text = 'version = 2\n[sources.theirs]\ntype = "files"\npath = "."\n'

    def appear() -> bool:
        (repo / "indexed.toml").write_text(text, encoding="utf-8")
        return True

    Script(
        monkeypatch,
        (SETUP, True),
        ("Add a new source", True),
        *_files("acme-code"),
        ("Add a new source", False),
        ("Create", appear),
    )

    out = _ok(_init(monkeypatch, repo))

    assert (repo / "indexed.toml").read_text("utf-8") == text
    assert "left it alone" in out


# --- after create ------------------------------------------------------------


def test_create_offers_the_setup_with_the_new_collection_picked(tmp_path, monkeypatch):
    seed_v2_collection(_store(), "other-wiki", documents=[])
    repo = _repo(tmp_path / "acme")
    script = Script(
        monkeypatch,
        (SETUP, True),
        ("existing collections", ["acme-docs"]),
        ("Add a new source", True),
        *_files("acme-code"),
        ("Add a new source", False),
        ("Create", True),
    )

    _ok(_create(monkeypatch, repo))

    assert not script.answers
    assert script.asked[0][2][1]["default"] is False
    assert "cover only what the file lists" in script.asked[0][1]
    assert script.asked[1][2][1]["checked"] == ("acme-docs",)
    assert _toml(repo)["collections"] == {"use": ["acme-docs"]}
    assert _built("acme-code")


@pytest.mark.parametrize(
    "answer",
    [False, typer.Exit(130), KeyboardInterrupt(), RuntimeError("boom")],
    ids=["declined", "cancel", "ctrl-c", "error"],
)
def test_a_stopped_offer_keeps_the_create_successful(tmp_path, monkeypatch, answer):
    repo = _repo(tmp_path / "acme")
    script = Script(monkeypatch, (SETUP, answer))

    _ok(_create(monkeypatch, repo))

    assert not script.answers
    assert _built("acme-docs")
    assert not (repo / "indexed.toml").exists()


def test_a_failed_build_keeps_the_create_successful(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "acme")
    Script(
        monkeypatch,
        (SETUP, True),
        ("existing collections", ["acme-docs"]),
        ("Add a new source", True),
        ("Source type", "github"),
        ("Repositories", "acme/api"),
        ("URL", ""),
        ("Collection name", "acme-issues"),
        ("Add a new source", False),
        ("Create", True),
    )

    out = _ok(_create(monkeypatch, repo))

    assert "GITHUB_TOKEN" in out and "indexed init" in out
    assert (repo / "indexed.toml").is_file()


@pytest.mark.parametrize("where", ["local", "definition", "no-terminal", "simple"])
def test_create_does_not_offer(tmp_path, monkeypatch, where):
    # With a definition, an empty .git would fail the create itself.
    repo = _repo(tmp_path / "acme", git=where != "definition")
    args, root = [], []
    if where == "local":
        args = ["--local"]
    elif where == "definition":
        (repo / "indexed.toml").write_text(
            'version = 2\n[collections]\nuse = ["acme-docs"]\n', encoding="utf-8"
        )
    elif where == "simple":
        root = ["--simple-output"]
    script = Script(monkeypatch)
    if where == "no-terminal":
        monkeypatch.setattr(init_sources, "_interactive", lambda: False)

    _ok(_create(monkeypatch, repo, *args, root=root))

    assert script.asked == []


def test_the_wizard_still_prints_the_rerun_line(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "acme")
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    script = Script(
        monkeypatch,
        ("Create a collection from", "files"),
        ("Path", str(repo / "docs")),
        ("Collection name", "acme-docs"),
        ("Create this collection", True),
        (SETUP, typer.Exit(130)),
    )

    out = _ok(_cli(monkeypatch, repo, "index", "create"))

    assert not script.answers
    assert "Run this again with:" in out
