"""`--output json` for every command that does not speak a protocol (R3)."""

from __future__ import annotations

import io
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from typer.core import TyperGroup
from typer.testing import CliRunner

from indexed.cli import output, output_runner, search_browser
from indexed.cli.app import app
from indexed.cli.installer.spec import HOSTS
from indexed.cli.knowledge.commands import _create_helpers, remove, update
from indexed.cli.knowledge.commands import watch_service
from indexed.core import engine
from indexed.core.collection_models import CollectionInfo, CollectionStatus
from indexed.core.errors import CoreV2Error

pytestmark = pytest.mark.unit

ENVELOPE_KEYS = [
    "schema",
    "command",
    "ok",
    "exit_code",
    "elapsed_ms",
    "version",
    "store",
    "data",
    "warnings",
    "errors",
]


@pytest.fixture(autouse=True)
def workspace(home, monkeypatch):
    monkeypatch.setattr("webbrowser.open", _no_browser)
    return home.parent / "work"


def _no_browser(*_args, **_kwargs):
    raise AssertionError("a browser was opened in machine mode")


def _lines(*args, env=None):
    result = CliRunner().invoke(app, ["--output", "json", *args], env=env)
    return result, [json.loads(line) for line in result.stdout.splitlines()]


def _run(*args, env=None):
    result = CliRunner().invoke(app, list(args), env=env)
    document = json.loads(result.stdout)
    assert list(document) == ENVELOPE_KEYS
    assert document["schema"] == "indexed.cli/1"
    assert document["exit_code"] == result.exit_code, result.stdout
    assert document["ok"] is (result.exit_code == 0)
    assert bool(document["errors"]) is (result.exit_code != 0), result.stdout
    return document


def _json(*args, env=None):
    return _run("--output", "json", *args, env=env)


def _error(document):
    (entry,) = document["errors"]
    return entry


def _info(name="demo", documents=2, chunks=4, size=100):
    return CollectionInfo(
        name=name,
        source_type="localFiles",
        number_of_documents=documents,
        number_of_chunks=chunks,
        disk_size_bytes=size,
        updated_time="2026-01-01T00:00:00+00:00",
    )


def _status(name="demo"):
    return CollectionStatus(
        name=name,
        number_of_documents=2,
        number_of_chunks=4,
        updated_time="2026-01-01T00:00:00+00:00",
        last_modified_document_time="",
        indexers=["idx"],
        source_type="localFiles",
    )


# --- every command -------------------------------------------------------------


def _leaves(command, ctx, tokens=()):
    if not isinstance(command, TyperGroup):
        yield list(tokens)
        return
    for name in command.list_commands(ctx):
        child = command.get_command(ctx, name)
        child_ctx = child.context_class(child, info_name=name, parent=ctx)
        yield from _leaves(child, child_ctx, (*tokens, name))


def _all_routes():
    root = typer.main.get_command(app)
    ctx = root.context_class(root, info_name="indexed")
    routes = {}
    for tokens in _leaves(root, ctx):
        routes.setdefault(
            output_runner.Route(tokens, None, None, [], True).name, tokens
        )
    return routes


ROUTES = _all_routes()


def test_every_command_is_covered_or_excluded():
    missing = set(ROUTES) - output_runner._EXCLUDED - output_runner._COVERED
    assert not missing
    assert {"install pi", "index create github", "runtime stop"} <= set(ROUTES)


#: Arguments that keep a bare run off the network.
_SAFE_ARGS = {"init": ["--skip-model"]}


@pytest.mark.parametrize(
    "route", sorted(set(ROUTES) - output_runner._EXCLUDED - {"info license"})
)
def test_every_command_answers_with_an_envelope(route):
    document = _json(
        *shlex.split(shlex.join(ROUTES[route])), *_SAFE_ARGS.get(route, [])
    )
    assert document["command"] == route
    assert not any("not supported" in e["message"] for e in document["errors"])
    if document["ok"]:
        assert document["data"] is not None, f"{route} succeeded without data"
    else:
        assert _error(document)["code"] != "internal_error", document["errors"]


def test_license_is_data_and_opens_no_pager(monkeypatch):
    class Response(io.BytesIO):
        pass

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Response(b"MIT"))
    data = _json("license")["data"]
    assert (data["source"], data["text"]) == ("remote", "MIT")


def test_version_is_data():
    document = _json("--version")
    assert document["data"] == {"version": document["version"]}


def test_bare_indexed_lists_the_next_commands():
    document = _json()
    assert document["command"] == "indexed"
    assert "indexed index search" in [
        c["command"] for c in document["data"]["commands"]
    ]


@pytest.mark.parametrize(
    "args", [["mcp", "--help"], ["mcp", "run", "--help"], ["lsp", "--help"]]
)
def test_protocol_help_is_not_raw_text(args):
    assert "Usage:" in _json(*args)["data"]["help"]


def test_unknown_route_hint_does_not_repeat_itself(monkeypatch):
    monkeypatch.setattr(output_runner, "_COVERED", frozenset())
    assert _error(_json("debug"))["hint"] == "indexed --help"


# --- create --------------------------------------------------------------------


@pytest.fixture
def engine_rows(monkeypatch):
    rows: dict[str, CollectionInfo] = {}

    def inspect(names=None, **_kwargs):
        return [rows[n] for n in (names or rows) if n in rows]

    monkeypatch.setattr(engine, "inspect", inspect)
    monkeypatch.setattr(update, "inspect", inspect, raising=False)
    monkeypatch.setattr(remove, "inspect", inspect, raising=False)
    return rows


def _create_args(tmp_path):
    (tmp_path / "docs").mkdir(exist_ok=True)
    return ["index", "create", "files", "-c", "demo", "--path", str(tmp_path / "docs")]


def test_create_reports_the_collection(workspace, engine_rows, monkeypatch):
    def create(configs, **_kwargs):
        engine_rows["demo"] = _info(documents=3, chunks=7, size=900)

    monkeypatch.setattr(_create_helpers, "svc_create", create, raising=False)
    monkeypatch.setattr(
        _create_helpers, "svc_status", lambda *a, **k: [_status()], raising=False
    )
    document = _json(*_create_args(workspace))
    (entry,) = document["data"]["collections"]
    assert entry.pop("duration_ms") >= 0
    assert entry == {
        "name": "demo",
        "source_type": "localFiles",
        "status": "created",
        "documents": 3,
        "chunks": 7,
        "deltas": {"documents": 3, "chunks": 7},
        "size_bytes": 900,
        "error": None,
    }
    assert document["store"]["path"]


def test_create_failure_lists_the_collection(workspace, engine_rows, monkeypatch):
    def create(configs, **_kwargs):
        raise RuntimeError("cannot reach https://bob:hunter2@example.com/x")

    monkeypatch.setattr(_create_helpers, "svc_create", create, raising=False)
    document = _json(*_create_args(workspace))
    (entry,) = document["data"]["collections"]
    assert entry["status"] == "failed"
    assert entry["error"] == _error(document)
    assert entry["error"]["code"] == "source_failed"
    assert "hunter2" not in json.dumps(document)
    assert document["exit_code"] == 1


def test_create_without_a_path_is_missing_argument(engine_rows):
    document = _json("index", "create", "files", "-c", "demo")
    assert _error(document)["code"] == "missing_argument"
    assert _error(document)["hint"] == "--path"
    assert document["data"]["collections"][0]["status"] == "failed"


def test_create_over_an_existing_collection_needs_force(workspace, monkeypatch):
    monkeypatch.setattr(engine, "collection_exists", lambda *a, **k: True)
    monkeypatch.setattr(engine, "preflight_create", lambda *a, **k: None)
    error = _error(_json(*_create_args(workspace)))
    assert (error["code"], error["hint"]) == ("confirmation_required", "--force")


def test_interrupted_create_is_cancelled(workspace, engine_rows, monkeypatch):
    def create(configs, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(_create_helpers, "svc_create", create, raising=False)
    document = _json(*_create_args(workspace))
    assert document["exit_code"] == 130
    assert _error(document)["code"] == "cancelled"
    assert document["data"]["collections"][0]["error"]["code"] == "cancelled"


@pytest.mark.parametrize(
    "text",
    ["secret_documents_collection_for_the_team", "sk_learn_notes"],
)
def test_ordinary_names_are_not_mistaken_for_tokens(text):
    assert output.clean(text) == text


# --- update --------------------------------------------------------------------


@pytest.fixture
def updating(monkeypatch, engine_rows):
    engine_rows.update(a=_info("a"), b=_info("b"))
    failing: dict[str, Exception] = {}

    def run(configs, *_args, **_kwargs):
        name = configs[0].name
        if name in failing:
            raise failing[name]
        engine_rows[name] = _info(name, documents=5, chunks=9, size=300)

    def status(names=None, **_kwargs):
        return [_status(n) for n in (names or engine_rows) if n in engine_rows]

    monkeypatch.setattr(update, "svc_status", status, raising=False)
    monkeypatch.setattr(update, "update_service", run, raising=False)
    monkeypatch.setattr(engine, "require_live_source", lambda *a, **k: None)
    return failing


def test_update_reports_every_collection(updating):
    updating["b"] = RuntimeError("source went away token=abc123secret")
    document = _json("index", "update")
    first, second = document["data"]["collections"]
    assert first["status"] == "updated"
    assert first["deltas"] == {"documents": 3, "chunks": 5}
    assert (first["documents"], first["size_bytes"]) == (5, 300)
    assert second["status"] == "failed"
    assert second["error"] == _error(document)
    assert second["error"]["code"] == "source_failed"
    assert "abc123secret" not in json.dumps(document)
    assert document["exit_code"] == 1


def test_update_engine_refusal_still_lists_the_collection(updating):
    updating["a"] = CoreV2Error("nope")
    document = _json("index", "update", "a")
    assert document["data"]["collections"][0]["status"] == "failed"
    assert document["data"]["collections"][0]["error"]["message"] == "nope"


def test_update_unknown_collection(updating):
    assert _error(_json("index", "update", "zz"))["code"] == "collection_not_found"


def test_update_of_an_empty_store(engine_rows, monkeypatch):
    monkeypatch.setattr(update, "svc_status", lambda *a, **k: [], raising=False)
    document = _json("index", "update")
    assert document["data"] == {"collections": []}
    assert document["warnings"][0]["code"] == "no_collections"


# --- remove --------------------------------------------------------------------


@pytest.fixture
def removing(monkeypatch, engine_rows, tmp_path):
    engine_rows["demo"] = _info()
    removed: list[str] = []
    monkeypatch.setattr(
        remove, "clear", lambda names, **k: removed.extend(names), raising=False
    )
    monkeypatch.setattr(
        remove, "collection_exists", lambda *a, **k: False, raising=False
    )
    return removed


def test_remove_needs_force(removing):
    error = _error(_json("index", "remove", "demo"))
    assert (error["code"], error["hint"]) == ("confirmation_required", "--force")
    assert removing == []


def test_remove_needs_force_under_simple_output_too(removing):
    _error(_json("--simple-output", "index", "remove", "demo"))
    assert removing == []


def test_remove_reports_what_went(removing):
    store = _json("index", "remove", "demo", "--force")["store"]["path"]
    assert removing == ["demo"]
    removing.clear()
    directory = Path(store) / "demo"
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text("x" * 40)
    data = _json("index", "remove", "demo", "--force")["data"]
    assert data == {
        "name": "demo",
        "path": str(directory),
        "documents": 2,
        "chunks": 4,
        "bytes_freed": 40,
    }


def test_remove_failure(removing, monkeypatch):
    def clear(*_a, **_k):
        raise OSError("disk says no")

    monkeypatch.setattr(remove, "clear", clear, raising=False)
    assert _error(_json("index", "remove", "demo", "-f"))["code"] == "storage_error"


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["index", "remove"], "missing_argument"),
        (["index", "remove", "zz", "-f"], "collection_not_found"),
        (["index", "remove", "a", "-c", "b"], "usage_error"),
        (["index", "update", "a", "-c", "b"], "usage_error"),
        (["index", "watch"], "missing_argument"),
        (["index", "watch", "demo", "--debounce", "0"], "usage_error"),
    ],
)
def test_refusals_have_codes(removing, args, code):
    assert _error(_json(*args))["code"] == code


@pytest.mark.parametrize("name", ["/etc", "."])
@pytest.mark.parametrize(
    "args",
    [
        ["index", "search", "q", "-c"],
        ["index", "inspect"],
        ["index", "update", "-c"],
        ["index", "remove", "-f", "-c"],
        ["index", "watch", "-c"],
    ],
)
def test_a_path_is_not_a_collection(args, name):
    assert _error(_json(*args, name))["code"] == "collection_not_found"


# --- watch ---------------------------------------------------------------------


def _fake_watch(monkeypatch, root, update):
    """A watch over one ``demo`` collection whose passes call ``update``."""
    monkeypatch.setattr(engine, "status", lambda *a, **k: [_status()])
    monkeypatch.setattr(engine, "require_live_source", lambda *a, **k: None)
    monkeypatch.setattr(engine, "update", update)
    target = watch_service.WatchTarget("demo", str(root))
    monkeypatch.setattr(watch_service, "resolve_watch_target", lambda *a, **k: target)


@pytest.fixture
def watching(monkeypatch, engine_rows, tmp_path):
    engine_rows["demo"] = _info()
    outcomes: list[Exception | None] = []

    def run(*_args, **_kwargs):
        outcome = outcomes.pop(0)
        if outcome:
            raise outcome

    _fake_watch(monkeypatch, tmp_path, run)

    def loop(*, apply_update, **_kwargs):
        while outcomes:
            try:
                apply_update()
            except Exception:
                pass
        return 0

    monkeypatch.setattr(watch_service, "run_watch_loop", loop)
    return outcomes


def test_watch_prints_one_line_per_pass(watching):
    watching.extend([None, RuntimeError("boom"), None])
    result, lines = _lines("index", "watch", "demo")
    assert result.exit_code == 0
    assert [line["ok"] for line in lines] == [True, False, True]
    assert [line["data"]["collections"][0]["status"] for line in lines] == [
        "updated",
        "failed",
        "updated",
    ]
    assert lines[1]["errors"][0]["code"] == "source_failed"
    assert lines[2]["errors"] == []


def test_watch_once_is_one_line(watching):
    watching.append(RuntimeError("boom"))
    result, lines = _lines("index", "watch", "demo", "--once")
    (line,) = lines
    assert (result.exit_code, line["ok"]) == (1, False)
    assert line["data"]["collections"][0]["status"] == "failed"


def test_watch_that_never_passes_still_answers(watching):
    result, lines = _lines("index", "watch", "demo")
    (line,) = lines
    assert line["data"] == {"collections": []}


def test_watch_loop_failure_adds_a_last_line(watching, monkeypatch):
    monkeypatch.setattr(watch_service, "run_watch_loop", lambda **_k: 1)
    result, lines = _lines("index", "watch", "demo")
    (line,) = lines
    assert (line["ok"], line["exit_code"]) == (False, 1)


# --- config --------------------------------------------------------------------


@pytest.fixture
def configured(workspace):
    path = workspace.parent / "home" / ".indexed" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '[sources.jira]\nurl = "https://bob:hunter2@jira.example.com"\n'
        'api_token = "sekret-value"\nquery = "project = X"\n'
    )
    return path


@pytest.mark.parametrize(
    "args",
    [
        ["config", "list"],
        ["config", "get", "sources"],
        ["config", "get", "sources.jira.url"],
        ["config", "get", "sources.jira.api_token"],
        ["config", "set", "sources.jira.api_token", "other-sekret", "--dry-run"],
        ["config", "set", "sources.jira", '{"api_token": "other-sekret"}', "--dry-run"],
    ],
)
def test_config_never_shows_a_secret(configured, args):
    text = json.dumps(_json(*args))
    assert "hunter2" not in text
    assert "sekret" not in text


def test_config_values_name_their_layer(configured):
    data = _json("config", "get", "sources.jira.url")["data"]
    assert data["key"] == "sources.jira.url"
    assert data["value"] == "https://***@jira.example.com"
    assert data["source"] == str(configured)

    listed = _json("config", "list", env={"INDEXED__CORE__V2__SEARCH__MAX_DOCS": "3"})[
        "data"
    ]
    assert listed["values"]["sources"]["jira"]["api_token"] == "*****"
    assert listed["sources"]["sources.jira.url"] == str(configured)
    assert listed["sources"]["core.v2.search.max_docs"] == "Environment"
    assert listed["sources"]["core.engine"] == "default"


def test_config_set_reports_the_file(configured):
    data = _json("config", "set", "core.v2.search.max_docs", "7")["data"]
    assert (data["value"], data["applied"]) == (7, True)
    assert data["path"] == str(configured)


def test_config_set_refuses_a_bad_engine(configured):
    assert (
        _error(_json("config", "set", "core.engine", "v9"))["code"] == "config_invalid"
    )


def test_config_validate(configured):
    assert _json("config", "validate")["data"]["valid"] is True
    configured.write_text('[core.v2.search]\nmax_docs = "password=oops"\n')
    document = _json("config", "validate")
    assert document["data"]["valid"] is False
    assert document["data"]["errors"][0]["source"] == str(configured)
    assert _error(document)["code"] == "config_invalid"
    assert "oops" not in json.dumps(document)


# --- install and init ----------------------------------------------------------


@pytest.mark.parametrize("host", sorted(HOSTS))
def test_install_dry_run_lists_the_changes(host):
    data = _json("install", host, "--dry-run")["data"]
    assert data["action"] == "install"
    assert data["dry_run"] is True
    assert data["changes"]
    assert all(c["path"] and c["action"] for c in data["changes"])
    assert not any(Path(c["path"]).exists() for c in data["changes"])


def test_install_then_remove():
    assert _json("install", "droid")["data"]["dry_run"] is False
    data = _json("install", "droid", "--remove")["data"]
    assert data["action"] == "remove"
    assert data["changes"][0]["action"] == "removed"
    again = _json("install", "droid", "--remove")["data"]
    assert again["changes"][0]["action"] == "unchanged"


def test_install_over_a_foreign_entry_needs_force(workspace):
    path = workspace.parent / "home" / ".factory" / "mcp.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"mcpServers": {"indexed": {"command": "other"}}}')
    error = _error(_json("install", "droid"))
    assert (error["code"], error["hint"]) == ("confirmation_required", "--force")


def test_install_with_a_broken_file(workspace):
    path = workspace.parent / "home" / ".factory" / "mcp.json"
    path.parent.mkdir(parents=True)
    path.write_text("{")
    assert _error(_json("install", "droid"))["code"] == "config_invalid"


def test_init_names_what_it_touched():
    data = _json("init", "--skip-model")["data"]
    assert data["paths"]["collections"].endswith("collections")
    assert data["model"]["action"] == "skipped"
    assert data["sources"] == []


# --- carried fixes -------------------------------------------------------------


def test_exception_text_is_redacted(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError(
            "https://bob:hunter2@x.test token=abc123 ghp_abcdefghij0123456789 "
            "Authorization: Bearer zzzzzzzzzzzz"
        )

    monkeypatch.setattr(engine, "runtime_status", boom)
    result = CliRunner().invoke(app, ["--output", "json", "runtime", "status"])
    for secret in ("hunter2", "abc123", "ghp_abc", "zzzzzzzz"):
        assert secret not in result.output


def test_browser_messages_and_addresses_lose_bidi_controls(monkeypatch):
    printed: list[str] = []
    monkeypatch.setattr(
        search_browser.console, "print", lambda text, **_k: printed.append(text.plain)
    )
    search_browser._say("a\u202eb\u2066c\u2028d\u2029e")
    assert printed == ["abcde"]

    opened: list[str] = []
    monkeypatch.setattr(search_browser, "_open_web", opened.append)
    monkeypatch.setattr(search_browser, "print_error", printed.append)
    hit = {"url": "https://x.test/\u2066evil", "chunk": {}, "collection": "demo"}
    search_browser._open(hit, lambda _name: None)
    assert opened == []
    assert printed[-2].startswith("Cannot open")
    assert printed[-1] == "https://x.test/evil"


def test_broken_definition_is_config_invalid(workspace):
    (workspace / "indexed.toml").write_text("[sources\n")
    error = _error(_json("index", "inspect"))
    assert error["code"] == "config_invalid"
    assert error["hint"] == "INDEXED_WORKSPACE"


def test_missing_storage_is_a_storage_error(monkeypatch):
    def expand(*_a, **_k):
        raise FileNotFoundError("docstore.json")

    monkeypatch.setattr("indexed.cli.knowledge.commands.expand.svc_expand", expand)
    result = CliRunner().invoke(app, ["--output", "json", "index", "expand", "x"])
    assert json.loads(result.stdout)["errors"][0]["code"] == "storage_error"
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("raised", [KeyboardInterrupt(), EOFError(), typer.Abort()])
def test_cancelling_has_its_own_code(monkeypatch, raised):
    def boom(*_a, **_k):
        raise raised

    monkeypatch.setattr(engine, "runtime_status", boom)
    assert _error(_json("runtime", "status"))["code"] == "cancelled"


@pytest.mark.parametrize(
    "args", [["index", "search"], ["debug"], ["nope"], ["mcp", "--help"]]
)
def test_closed_stderr_still_answers(args):
    command = shlex.join(
        [sys.executable, "-m", "indexed.cli.app", "--output", "json", *args]
    )
    done = subprocess.run(
        ["sh", "-c", f"{command} 2>&-"], capture_output=True, text=True, timeout=60
    )
    assert json.loads(done.stdout)["exit_code"] == done.returncode
