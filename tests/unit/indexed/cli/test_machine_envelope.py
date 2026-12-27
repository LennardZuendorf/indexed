"""`--output json`: one `indexed.cli/1` document for every way out (R3)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import click
import pytest
from typer.testing import CliRunner

from indexed.cli import output, output_runner
from indexed.cli.app import app
from indexed.cli.knowledge.commands import search as search_command
from indexed.cli.utils import simple_output
from indexed.config.errors import (
    ConfigurationError,
    IndexedError,
    StorageError,
)
from indexed.core import engine
from indexed.core import errors as core_errors
from indexed.core.collection_models import CollectionInfo, CollectionStatus

from .test_envelope_commands import ENVELOPE_KEYS, _error, _json, _run

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    simple_output.reset_simple_output()
    yield tmp_path
    assert not output.active()
    # --simple-output leaves its flag set for the rest of the process.
    simple_output.reset_simple_output()


def _status(name="demo"):
    return CollectionStatus(
        name=name,
        number_of_documents=2,
        number_of_chunks=4,
        updated_time="2026-01-01T00:00:00+00:00",
        last_modified_document_time="",
        indexers=["idx"],
        source_type="localFiles",
        freshness={"status": "fresh"},
    )


def _result(*chunks, **extra):
    return {
        "scoreKind": "cosine",
        "sourceType": "localFiles",
        "results": [
            {
                "id": "a.md",
                "url": "file:///x/a.md",
                "matchedChunks": [
                    {
                        "chunkNumber": number,
                        "score": score,
                        "content": {"indexedData": text},
                    }
                    for number, (score, text) in enumerate(chunks)
                ],
            }
        ],
        **extra,
    }


@pytest.fixture
def searching(monkeypatch):
    """The search command over fakes; set ``.results`` and ``.names``."""
    state = SimpleNamespace(
        results={"demo": _result((0.6, "Secrets live here."), (0.9, "No match."))},
        names=["demo"],
    )

    def status(names=None, **kwargs):
        wanted = state.names if names is None else names
        return [_status(name) for name in wanted if name in state.names]

    monkeypatch.setattr(search_command, "status", status, raising=False)
    monkeypatch.setattr(engine, "status", status)
    monkeypatch.setattr(
        engine,
        "engine_descriptors",
        lambda names, **kw: [
            SimpleNamespace(name=name, engine_version="2", embedding_model="m")
            for name in names
            if name in state.names
        ],
    )
    monkeypatch.setattr(
        search_command,
        "svc_search",
        lambda query, **kw: state.results,
        raising=False,
    )
    return state


# --- selecting the mode -------------------------------------------------------


@pytest.mark.parametrize(
    "route",
    [["index", "search"], ["search"], ["knowledge", "search"], ["index search"]],
)
def test_every_alias_reports_the_canonical_route(searching, route):
    document = _json(*route, "secrets")

    assert document["command"] == "index search"
    assert document["ok"] is True


def test_environment_variable_selects_it(searching):
    document = _run("index", "search", "q", env={"INDEXED_OUTPUT": "json"})

    assert document["command"] == "index search"


def test_output_text_wins_over_the_variable(searching):
    result = CliRunner().invoke(
        app,
        ["--output", "text", "search", "secrets"],
        env={"INDEXED_OUTPUT": "json"},
    )

    assert result.exit_code == 0
    assert not result.stdout.lstrip().startswith("{")


@pytest.mark.parametrize("flag", ["--json", None])
def test_without_the_option_payloads_are_unchanged(searching, flag):
    args = ["search", "secrets", "--json"] if flag else ["--simple-output"]
    if flag is None:
        args += ["search", "secrets"]

    payload = json.loads(CliRunner().invoke(app, args).stdout)

    assert payload["schema"] == "indexed.search/1"
    assert "limits" not in payload and "collection_details" not in payload
    assert all("rank" not in hit for hit in payload["documents"][0]["hits"])


def test_an_unknown_format_is_a_usage_error():
    result = CliRunner().invoke(app, ["--output", "yaml", "index", "inspect"])

    assert result.exit_code == 2
    # CI forces colour, which splits the option name with escape codes.
    assert "--output" in click.unstyle(result.output)


@pytest.mark.parametrize(
    "args",
    [["lsp"], ["mcp"], ["mcp", "run"], ["mcp", "dev"], ["mcp run"]],
)
def test_protocol_commands_are_left_alone(args):
    from typer.main import get_command

    from indexed.cli.output_runner import is_machine_run

    root = get_command(app)

    assert not is_machine_run(root, ["--output", "json", *args])
    assert is_machine_run(root, ["--output=json", "mcp", "inspect"])


def test_shell_completion_is_left_alone(monkeypatch):
    from typer.main import get_command

    from indexed.cli.output_runner import is_machine_run

    monkeypatch.setenv("_INDEXED_COMPLETE", "complete_bash")

    assert not is_machine_run(get_command(app), ["--output", "json"])


# --- index search -------------------------------------------------------------


def test_search_data_extends_the_search_payload(searching):
    document = _json("index", "search", "where are secrets", "-l", "4")

    data = document["data"]
    assert data["schema"] == "indexed.search/1"
    assert data["query"] == "where are secrets"
    ranked = {hit["text"]: hit for hit in data["documents"][0]["hits"]}
    assert ranked["No match."]["rank"] == 1
    assert ranked["No match."]["matched_terms"] == []
    assert ranked["Secrets live here."]["rank"] == 2
    assert ranked["Secrets live here."]["matched_terms"] == ["secrets"]
    assert data["collection_details"] == {
        "demo": {
            "engine": "2",
            "embedding_model": "m",
            "updated_time": "2026-01-01T00:00:00+00:00",
            "freshness": {"status": "fresh"},
        }
    }
    assert data["limits"] == {
        "max_docs": 4,
        "max_chunks": 12,
        "min_relevance": 0.45,
        "rerank": False,
    }
    assert document["store"]["mode"] == "global"
    assert document["store"]["definition"] is None
    assert document["warnings"] == [] and document["errors"] == []


def test_search_json_flag_still_gets_the_envelope(searching):
    assert _json("search", "secrets", "--json")["data"]["limits"]["max_docs"]


def test_unknown_collection(searching):
    document = _json("index", "search", "q", "-c", "jira")

    assert document["data"] is None
    assert _error(document) == {
        "code": "collection_not_found",
        "message": "Collection 'jira' not found",
        "hint": "indexed index inspect",
    }


def test_unreadable_collection(searching):
    store = _json("search", "q")["store"]["path"]
    os.makedirs(os.path.join(store, "broken"), exist_ok=True)

    try:
        document = _json("search", "q", "-c", "broken")
    finally:
        os.rmdir(os.path.join(store, "broken"))

    assert _error(document)["code"] == "collection_unavailable"


def test_a_failed_collection_is_a_warning(searching):
    searching.names = ["demo", "other"]
    searching.results["other"] = {"error": "boom"}

    document = _json("search", "secrets")

    assert document["ok"] is True
    assert document["warnings"] == [
        {"code": "collection_unavailable", "message": "boom"}
    ]


def test_a_skipped_search_option_is_a_warning(searching):
    searching.results["demo"]["gitFilter"] = {"applied": False, "reason": "no-repo"}

    (warning,) = _json("search", "secrets")["warnings"]

    assert warning["code"] == "search_option_skipped"


def test_no_collections_is_an_empty_result(searching):
    searching.names = []
    searching.results = {}

    document = _json("search", "q")

    assert document["ok"] is True
    assert document["data"]["documents"] == []
    assert [w["code"] for w in document["warnings"]] == ["no_collections"]


@pytest.mark.parametrize(("named", "code"), [(True, 1), (False, 0)])
def test_nothing_searchable(searching, monkeypatch, named, code):
    broken = _status()
    broken.indexers = []
    monkeypatch.setattr(search_command, "status", lambda *a, **kw: [broken])

    document = _json("search", "q", *(["-c", "demo"] if named else []))

    assert document["exit_code"] == code
    if named:
        assert _error(document)["code"] == "collection_unavailable"
    else:
        assert document["data"]["documents"] == []
        assert document["warnings"][0]["code"] == "collection_unavailable"


def test_blank_query(searching):
    assert _error(_json("search", "  "))["code"] == "usage_error"


def test_bad_git_ref(searching, monkeypatch):
    monkeypatch.setattr(
        search_command,
        "_changed_since_problems",
        lambda *a: [("ref", "bad ref")],
    )

    error = _error(_json("search", "q", "--changed-since", "nope"))

    assert (error["code"], error["message"]) == ("usage_error", "bad ref")


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["search"], "missing_argument"),
        (["search", "q", "--bogus"], "usage_error"),
        (["search", "q", "--min-relevance", "2"], "usage_error"),
        (["search", "q", "-i"], "usage_error"),
        (["index"], "usage_error"),
        (["frobnicate"], "usage_error"),
        (["--bogus", "search", "q"], "usage_error"),
    ],
)
def test_usage_errors(searching, args, code):
    document = _json(*args)

    assert document["exit_code"] == 2
    assert _error(document)["code"] == code
    assert _error(document)["hint"].endswith("--help")


# --- crashes ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raised", "code", "exit_code"),
    [
        (ConfigurationError("bad"), "config_invalid", 2),
        (StorageError("disk"), "storage_error", 3),
        (IndexedError("other"), "internal_error", 1),
        (RuntimeError("crash"), "internal_error", 1),
        (core_errors.ModelAcquisitionError(
            "m", action="load", category="network", cache_dir="d", cache_state="empty"
        ), "source_failed", 1),
        (core_errors.CollectionRecoveryError("c", reason="r"),
         "collection_unavailable", 1),
        (KeyboardInterrupt(), "cancelled", 130),
        (EOFError(), "cancelled", 1),
        (SystemExit(4), "internal_error", 4),
    ],
)  # fmt: skip
def test_an_exception_is_still_one_document(
    searching, monkeypatch, raised, code, exit_code
):
    def boom(*args, **kwargs):
        print("half a table")
        raise raised

    monkeypatch.setattr(search_command, "svc_search", boom)

    document = _json("search", "q")

    assert document["exit_code"] == exit_code
    assert _error(document)["code"] == code
    assert document["store"] is not None


def test_broken_toml_is_config_invalid():
    import tomllib

    assert output.classify(tomllib.TOMLDecodeError("x", "", 0))[0] == "config_invalid"


def test_validation_errors_do_not_echo_their_input():
    from pydantic import BaseModel, ValidationError

    class Model(BaseModel):
        number: int

    with pytest.raises(ValidationError) as caught:
        Model(number="hunter2")

    assert "hunter2" not in output.classify(caught.value)[1]


# --- not covered yet, help ----------------------------------------------------


@pytest.mark.parametrize(
    ("args", "command"),
    [
        (["index", "create", "files", "-p", "."], "index create files"),
        (["remove", "demo"], "index remove"),
        (["config", "list"], "config list"),
        (["docs"], "info docs"),
        (["install"], "install"),
        ([], "indexed"),
    ],
)
def test_uncovered_commands_say_so_and_do_nothing(monkeypatch, args, command):
    import webbrowser

    monkeypatch.setattr(webbrowser, "open", lambda url: pytest.fail("ran"))
    monkeypatch.setattr(output_runner, "_COVERED", frozenset())

    document = _json(*args)

    assert document["command"] == command
    assert document["exit_code"] == 2
    assert "not supported with --output json yet" in _error(document)["message"]


@pytest.mark.parametrize(
    "args",
    [["--help"], ["index", "--help"], ["search", "--help"], ["remove", "--help"]],
)
def test_help_is_data(args):
    document = _json(*args)

    assert "Usage:" in document["data"]["help"]


# --- expand -------------------------------------------------------------------


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_expand_data_is_the_expand_payload(monkeypatch, flags):
    from indexed.cli.knowledge.commands import expand as expand_command

    payload = {"schema": "indexed.expand/1", "chunks": []}
    monkeypatch.setattr(expand_command, "svc_expand", lambda *a, **kw: payload)

    document = _json("expand", "iref1.x", *flags)

    assert document["command"] == "index expand"
    assert document["data"] == payload
    assert document["store"] is not None


@pytest.mark.parametrize(
    ("reason", "flags", "code"),
    [
        ("collection-missing", [], "collection_not_found"),
        ("collection-unusable", [], "collection_unavailable"),
        ("chunk-changed", ["--json"], "usage_error"),
    ],
)
def test_expand_stale_reference(monkeypatch, reason, flags, code):
    from indexed.cli.knowledge.commands import expand as expand_command

    def stale(*args, **kwargs):
        raise core_errors.StaleReferenceError(
            reason=reason,
            collection="demo",
            reference="iref1.x",
            document_id="a",
            chunk=1,
        )

    monkeypatch.setattr(expand_command, "svc_expand", stale)

    document = _json("expand", "iref1.x", *flags)

    assert document["exit_code"] == 1
    assert _error(document)["code"] == code


def test_expand_bad_reference():
    assert _error(_json("expand", "bad"))["code"] == "usage_error"


# --- inspect ------------------------------------------------------------------


@pytest.fixture
def inspecting(monkeypatch):
    rows = [
        CollectionInfo(
            name="demo",
            number_of_documents=2,
            number_of_chunks=4,
            disk_size_bytes=10,
        ),
        CollectionInfo(name="other", number_of_documents=1, number_of_chunks=1),
    ]
    monkeypatch.setattr(
        engine,
        "inspect",
        lambda names=None, **kw: [r for r in rows if not names or r.name in names],
    )
    monkeypatch.setattr(engine, "engine_descriptors", lambda names, **kw: [])
    monkeypatch.setattr(engine, "collection_exists", lambda name, **kw: name == "bad")
    return rows


def test_inspect_all(inspecting):
    document = _json("index", "inspect")

    data = document["data"]
    legacy = json.loads(
        CliRunner().invoke(app, ["--simple-output", "index", "inspect"]).stdout
    )
    assert data["collections"] == legacy
    assert data["totals"] == {
        "collections": 2,
        "documents": 3,
        "chunks": 5,
        "size_bytes": 10,
    }


def test_inspect_named_with_checkouts(inspecting, monkeypatch):
    from indexed.config import checkout_generations

    variants = [{"status": "stale", "ref": "main", "root": "/r"}]
    monkeypatch.setattr(checkout_generations, "inspect_checkouts", lambda *a: variants)

    data = _json("inspect", "demo")["data"]

    assert [c["name"] for c in data["collections"]] == ["demo"]
    assert data["collections"][0]["checkouts"] == variants
    assert data["totals"]["collections"] == 1


def test_inspect_empty_store(inspecting):
    inspecting.clear()

    data = _json("inspect")["data"]

    assert data["collections"] == [] and data["totals"]["documents"] == 0


@pytest.mark.parametrize(
    ("name", "code"),
    [("nope", "collection_not_found"), ("bad", "collection_unavailable")],
)
def test_inspect_missing(inspecting, name, code):
    assert _error(_json("inspect", name))["code"] == code


# --- the workspace definition -------------------------------------------------


def test_store_names_the_definition(searching, workspace):
    definition = workspace / "indexed.toml"
    definition.write_text(
        'version = 1\n[collections]\nuse = ["demo", "gone"]\n', encoding="utf-8"
    )

    document = _run("--local", "--output", "json", "search", "secrets")

    assert document["store"]["mode"] == "global"
    assert document["store"]["definition"] == str(definition)
    codes = [warning["code"] for warning in document["warnings"]]
    assert "store_notice" in codes and "collection_unavailable" in codes


def test_the_forced_simple_output_is_restored(searching):
    _json("search", "q")

    assert simple_output._simple_output_flag is None


def test_explicit_collection_outside_the_definition(searching, workspace):
    searching.names = ["demo", "other"]
    (workspace / "indexed.toml").write_text(
        'version = 1\n[collections]\nuse = ["demo"]\n', encoding="utf-8"
    )
    searching.results = {"other": _result((0.9, "text"))}

    document = _json("search", "q", "-c", "other")

    assert "outside_selection" in [w["code"] for w in document["warnings"]]


# --- the real process ---------------------------------------------------------


def _process(tmp_path, patch="", *args):
    code = f"{patch}\nfrom indexed.cli.app import main\nmain()"
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    env.pop("INDEXED_OUTPUT", None)
    done = subprocess.run(
        [sys.executable, "-c", code, "--output", "json", *args],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=120,
    )
    document = json.loads(done.stdout)
    assert list(document) == ENVELOPE_KEYS
    assert document["exit_code"] == done.returncode
    return document, done.stderr


def test_process_success(tmp_path):
    document, _ = _process(tmp_path, "", "index", "inspect")

    assert document["ok"] is True
    assert document["data"]["collections"] == []


def test_process_usage_error(tmp_path):
    document, _ = _process(tmp_path, "", "index", "search", "--bogus")

    assert (document["exit_code"], _error(document)["code"]) == (2, "usage_error")


def test_process_crash_with_native_noise(tmp_path):
    patch = """
import os
from indexed.core import engine
def boom(*a, **kw):
    print("python noise")
    os.write(1, b"native noise")
    raise RuntimeError("kaboom")
engine.inspect = boom
"""

    document, stderr = _process(tmp_path, patch, "index", "inspect")

    assert _error(document)["message"] == "RuntimeError: kaboom"
    assert "python noise" in stderr and "native noise" in stderr
    assert "Traceback" in stderr


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("index", "inspect"), 0), (("index", "search", "--bogus"), 2)],
)
def test_process_with_stdout_closed_keeps_the_exit_code(tmp_path, args, expected):
    # What ``>&-`` leaves behind: no descriptor and no ``sys.stdout``.
    code = (
        "import os, sys\nos.close(1)\nsys.stdout = sys.__stdout__ = None\n"
        "from indexed.cli.app import main\nmain()"
    )
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    env.pop("INDEXED_OUTPUT", None)

    done = subprocess.run(
        [sys.executable, "-c", code, "--output", "json", *args],
        stderr=subprocess.PIPE,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=120,
    )

    assert done.returncode == expected, done.stderr
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize(
    ("section", "expected"), [("LOGGING", ["logging"]), ("nope", [])]
)
def test_config_list_keeps_only_the_named_section(monkeypatch, section, expected):
    monkeypatch.setenv("INDEXED__logging__level", "ERROR")
    monkeypatch.setenv("INDEXED__mcp__log_level", "ERROR")

    data = _json("config", "list", section)["data"]

    assert list(data["values"]) == expected
    assert {key.split(".")[0] for key in data["sources"]} == set(expected)


# --- the global-store scope note ----------------------------------------------


@pytest.mark.parametrize("flags", [["--json"], []])
def test_a_search_no_definition_places_says_it_read_the_global_store(searching, flags):
    data = _json("search", "secrets", *flags)["data"]

    assert data["scope"]["kind"] == "global_store"


def test_an_empty_global_store_carries_the_scope_note(searching):
    searching.names = []
    searching.results = {}

    assert _json("search", "q")["data"]["scope"]["kind"] == "global_store"


def test_the_text_view_says_it_read_the_global_store(searching):
    result = CliRunner().invoke(app, ["search", "secrets"])

    assert "No indexed.toml applies" in " ".join(result.output.split())


@pytest.mark.parametrize("source", ["definition", "local"])
def test_a_placed_search_carries_no_scope_note(searching, workspace, source):
    if source == "definition":
        (workspace / "indexed.toml").write_text(
            'version = 1\n[collections]\nuse = ["demo"]\n', encoding="utf-8"
        )
        args = ["search", "secrets"]
    else:
        args = ["--local", "search", "secrets"]

    document = _json(*args)

    assert "scope" not in document["data"]
    text = CliRunner().invoke(app, args).output
    assert "No indexed.toml applies" not in " ".join(text.split())
