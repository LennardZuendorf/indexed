"""Review fixes for the `indexed.cli/1` envelope."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.knowledge.commands import _create_helpers, history, update, watch
from indexed.cli.knowledge.commands import watch_service
from indexed.config.service import ConfigService
from indexed.core import engine
from indexed.core.errors import CoreV2Error

from .test_envelope_commands import _error, _fake_watch, _info, _json, _status

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("home")]


_SECRET_KEYS = [
    "sources.x.apikey",
    "sources.x.api_key",
    "sources.x.openai_api_key",
    "sources.x.access_key",
    "sources.x.private_key",
    "sources.x.cookie",
    "sources.x.auth",
    "sources.x.authorization",
    "sources.x.pat",
    "sources.x.github_pat",
]


@pytest.mark.parametrize("key", _SECRET_KEYS)
@pytest.mark.parametrize(
    "root", [["--output", "json"], [], ["--simple-output"]], ids=["json", "text", "s"]
)
@pytest.mark.parametrize("dry_run", [True, False])
def test_config_set_never_prints_a_secret(home, key, root, dry_run):
    args = [*root, "config", "set", key, "SEKRET5"]
    args += ["--dry-run"] if dry_run else []
    first = CliRunner().invoke(app, args)
    assert first.exit_code == 0, first.output
    assert "SEKRET5" not in first.output
    # And again, now that there is a previous value.
    assert "SEKRET5" not in CliRunner().invoke(app, args).output
    for read in (["config", "list"], ["config", "get", key]):
        shown = CliRunner().invoke(app, [*root, *read])
        assert "SEKRET5" not in shown.output


def test_extra_arguments_to_config_set_are_not_echoed():
    result = CliRunner().invoke(
        app, ["--output", "json", "config", "set", "sources.x.cookie", "a", "SEKRET5"]
    )
    assert result.exit_code == 2
    assert "SEKRET5" not in result.output


def test_setting_a_secret_names_the_env_file(home):
    data = _json("config", "set", "sources.x.apikey", "SEKRET5")["data"]
    assert data["path"].endswith(".env")
    assert "SEKRET5" in Path(data["path"]).read_text()


# --- watch ---------------------------------------------------------------------


def test_a_watch_that_gives_up_names_the_reason(monkeypatch, tmp_path):
    def run(*_args, **_kwargs):
        raise RuntimeError("the disk is full")

    _fake_watch(monkeypatch, tmp_path, run)
    monkeypatch.setattr(engine, "inspect", lambda *a, **k: [_info()])

    def loop(*, apply_update, **_kwargs):
        for _ in range(3):
            with pytest.raises(RuntimeError):
                apply_update()
        return 1

    monkeypatch.setattr(watch_service, "run_watch_loop", loop)
    result = CliRunner().invoke(app, ["--output", "json", "index", "watch", "demo"])
    last = json.loads(result.stdout.splitlines()[-1])
    assert (last["exit_code"], last["ok"]) == (1, False)
    assert last["errors"] == [
        {
            "code": "source_failed",
            "message": "3 update passes failed: RuntimeError: the disk is full",
            "hint": None,
        }
    ]
    assert watch.app


def test_ctrl_c_during_a_streamed_pass_reads_cancelled(monkeypatch, tmp_path):
    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    _fake_watch(monkeypatch, tmp_path, interrupt)
    monkeypatch.setattr(engine, "inspect", lambda *a, **k: [_info()])
    monkeypatch.setattr(
        watch_service, "run_watch_loop", lambda *, apply_update, **_k: apply_update()
    )
    result = CliRunner().invoke(app, ["--output", "json", "index", "watch", "demo"])
    assert result.exit_code == 0, result.output
    (line,) = result.stdout.splitlines()
    document = json.loads(line)
    cancelled = {"code": "cancelled", "message": "Interrupted", "hint": None}
    assert document["errors"] == [cancelled]
    assert document["data"]["collections"][0]["error"] == cancelled


def test_an_unnamed_failure_does_not_dump_the_output(monkeypatch):
    def boom(*_args, **_kwargs):
        print("a whole table")
        raise SystemExit(4)

    monkeypatch.setattr(engine, "runtime_status", boom)
    error = _error(_json("runtime", "status"))
    assert error["message"] == "The command failed."


# --- sources -------------------------------------------------------------------


def _short(message):
    assert "input_value" not in message and "\n" not in message
    return message


def test_create_from_a_missing_directory():
    document = _json("index", "create", "files", "-c", "a", "--path", "../nope")
    error = _error(document)
    assert error["code"] == "source_failed"
    assert _short(error["message"]) == "Source path does not exist: ../nope"
    assert document["exit_code"] == 2


def test_create_from_an_empty_directory(monkeypatch, tmp_path):
    def create(*_a, **_k):
        raise CoreV2Error("No documents found for collection 'a'. Check the path.")

    monkeypatch.setattr(_create_helpers, "svc_create", create, raising=False)
    (tmp_path / "empty").mkdir()
    args = ["index", "create", "files", "-c", "a", "--path", str(tmp_path / "empty")]
    error = _error(_json(*args))
    assert error["code"] == "source_failed"
    assert _short(error["message"]).startswith("No documents found")


@pytest.mark.parametrize("wrapped", [CoreV2Error, RuntimeError])
def test_update_of_a_missing_directory(monkeypatch, wrapped):
    def run(*_a, **_k):
        raise wrapped(
            "v2 update failed: 1 validation error for FileSystemConfig\npath\n"
            "  Value error, Path does not exist: /x/gone [type=value_error, "
            "input_value='/x/gone', input_type=str]\n    For further information"
        )

    monkeypatch.setattr(
        update, "svc_status", lambda *a, **k: [_status()], raising=False
    )
    monkeypatch.setattr(update, "inspect", lambda *a, **k: [_info()], raising=False)
    monkeypatch.setattr(update, "update_service", run, raising=False)
    monkeypatch.setattr(engine, "inspect", lambda *a, **k: [_info()])
    monkeypatch.setattr(engine, "require_live_source", lambda *a, **k: None)
    document = _json("index", "update", "demo")
    error = _error(document)
    assert error["code"] == "source_failed"
    assert _short(error["message"]) == "Source path does not exist: /x/gone"
    assert document["data"]["collections"][0]["error"] == error


# --- create without a source, inspect of nothing ---------------------------------


@pytest.mark.parametrize(
    "args", [["index", "create"], ["create"], ["index", "create", "-c", "x"]]
)
def test_create_without_a_source_lists_them(args):
    document = _json(*args)
    error = _error(document)
    assert (document["exit_code"], error["code"]) == (2, "missing_argument")
    for source in ("files", "jira", "confluence", "outline", "notion", "github"):
        assert source in error["message"]
    assert error["hint"] == "indexed index create files"


def test_inspect_of_an_empty_store_is_json():
    assert _json("index", "inspect")["data"]["collections"] == []


# --- refusals, names, stores and write failures ----------------------------------


@pytest.mark.parametrize(
    ("host", "label"),
    [("claude-code", "Hook script"), ("codex", "Hook script"), ("codex", "Skill")],
)
def test_install_over_a_foreign_file_needs_force(host, label):
    changes = _json("install", host, "--dry-run")["data"]["changes"]
    path = Path(next(c["path"] for c in changes if c["label"] == label))
    path.parent.mkdir(parents=True)
    path.write_text("mine")
    error = _error(_json("install", host))
    assert (error["code"], error["hint"]) == ("confirmation_required", "--force")
    assert str(path) in error["message"]


@pytest.mark.parametrize(
    "args",
    [
        ["index", "create", "files", "-c", "a/b", "--path", "."],
        ["index", "history", "search", "q", "-c", "a/b"],
    ],
)
def test_an_invalid_collection_name_is_a_usage_error(monkeypatch, args):
    settings = SimpleNamespace(history=True, semantic_history=True)
    monkeypatch.setattr(history, "get_developer_config", lambda: settings)
    document = _json(*args)
    error = _error(document)
    assert (document["exit_code"], error["code"]) == (1, "usage_error")
    assert error["message"] == "Invalid collection name 'a/b'."


@pytest.mark.parametrize(
    "args",
    [
        ["index", "history", "search", "q", "-c", "a"],
        ["index", "history", "open", "h", "-c", "a"],
        ["index", "navigate", "f.py", "-c", "a", "--line", "0", "--character", "0"],
        ["runtime", "status"],
        ["runtime", "stop"],
    ],
)
def test_the_envelope_names_the_store(home, args):
    store = _json(*args)["store"]
    assert store["path"] == str(home / ".indexed" / "data" / "collections")


@pytest.mark.parametrize(
    ("raised", "code"),
    [(PermissionError, "storage_error"), (ValueError, "config_invalid")],
)
def test_config_set_names_why_it_failed(monkeypatch, raised, code):
    def refuse(*_a, **_k):
        raise raised("nope")

    monkeypatch.setattr(ConfigService, "set_value", refuse)
    assert _error(_json("config", "set", "core.x", "1"))["code"] == code
