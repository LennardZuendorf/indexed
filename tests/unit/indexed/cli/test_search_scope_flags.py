"""``index search -c a -c b``: a search scoped like a definition, without one."""

from __future__ import annotations

import json
import shlex
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from indexed.cli import search_browser
from indexed.cli.app import app
from indexed.cli.knowledge.commands import search as search_command
from indexed.cli.knowledge.commands import search_render
from indexed.cli.utils import prompts, simple_output
from indexed.config.storage import get_collections_path, get_global_root
from indexed.core.engine import CollectionStatus

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "200")
    simple_output.reset_simple_output()
    yield tmp_path
    simple_output.reset_simple_output()


def _status(name):
    return CollectionStatus(
        name=name,
        number_of_documents=1,
        number_of_chunks=1,
        updated_time="2026-01-01T00:00:00+00:00",
        last_modified_document_time="",
        indexers=["idx"],
        source_type="localFiles",
    )


def _hit():
    return {
        "scoreKind": "cosine",
        "results": [
            {
                "id": "a.md",
                "url": "file:///x/a.md",
                "matchedChunks": [
                    {
                        "chunkNumber": 0,
                        "score": 0.9,
                        "content": {"indexedData": "Secrets live here."},
                    }
                ],
            }
        ],
    }


@pytest.fixture
def searched(monkeypatch):
    """Three stored collections; records the names each search ran over."""
    state = SimpleNamespace(names=["a", "b", "c"], calls=[])

    def status(names=None, **kwargs):
        wanted = state.names if names is None else names
        return [_status(name) for name in wanted if name in state.names]

    def svc_search(query, *, configs, **kwargs):
        state.calls.append([config.name for config in configs])
        return {config.name: _hit() for config in configs}

    monkeypatch.setattr(search_command, "status", status, raising=False)
    monkeypatch.setattr(search_command, "svc_search", svc_search, raising=False)
    return state


def _run(*args):
    return CliRunner().invoke(app, ["--log-level", "ERROR", *args])


def _payload(*args):
    result = _run("index", "search", "q", *args, "--json")
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_repeated_c_searches_exactly_those_in_the_given_order(searched):
    payload = _payload("-c", "b", "-c", "a", "-c", "b")

    assert searched.calls == [["b", "a"]]
    assert [source["collection"] for source in payload["sources"]] == ["b", "a"]
    assert "scope" not in payload


def test_no_c_and_one_c_keep_the_global_store_note(searched):
    assert _payload()["scope"]["kind"] == "global_store"
    assert _payload("-c", "a")["scope"]["kind"] == "global_store"


def test_the_envelope_names_the_same_sources(searched):
    result = _run("--output", "json", "index", "search", "q", "-c", "b", "-c", "a")

    data = json.loads(result.stdout)["data"]
    assert [source["collection"] for source in data["sources"]] == ["b", "a"]


@pytest.mark.parametrize("view", [[], ["--compact"], ["--no-content"]])
def test_text_views_search_both(searched, view):
    result = _run("index", "search", "q", "-c", "a", "-c", "c", *view)

    assert result.exit_code == 0, result.output
    assert searched.calls == [["a", "c"]]


@pytest.mark.parametrize("mode", [["--json"], []], ids=["json", "text"])
def test_an_unknown_name_fails_the_search(searched, mode):
    result = _run("index", "search", "q", "-c", "a", "-c", "nope", *mode)

    assert result.exit_code == 1
    assert "Collection 'nope' not found" in result.stdout
    assert searched.calls == []


def test_an_unknown_name_in_the_envelope(searched):
    result = _run("--output", "json", "search", "q", "-c", "a", "-c", "nope")

    assert result.exit_code == 1
    assert json.loads(result.stdout)["errors"][0]["code"] == "collection_not_found"


def test_each_name_outside_the_definition_is_warned(
    searched, workspace, monkeypatch, seed_v2_collection
):
    # "a" must resolve in the real store to count as selected.
    monkeypatch.setenv("HOME", str(workspace))
    store = get_collections_path(get_global_root())
    seed_v2_collection(store, "a", documents=[])
    (workspace / "indexed.toml").write_text(
        'version = 1\n[collections]\nuse = ["a"]\n', encoding="utf-8"
    )

    result = _run("--output", "json", "search", "q", "-c", "b", "-c", "a", "-c", "c")

    document = json.loads(result.stdout)
    outside = [
        warning["message"]
        for warning in document["warnings"]
        if warning["code"] == "outside_selection"
    ]
    assert len(outside) == 2
    assert "'b'" in outside[0] and "'c'" in outside[1]
    assert searched.calls == [["b", "a", "c"]]


def test_managed_checkout_outside_the_definition_is_refused(
    searched, workspace, monkeypatch
):
    (workspace / "indexed.toml").write_text(
        'version = 1\n[collections]\nuse = ["a"]\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        "indexed.config.checkout_generations.is_managed",
        lambda path: path.name == "c",
    )

    result = _run("index", "search", "q", "-c", "a", "-c", "c", "--json")

    assert result.exit_code == 1
    assert "outside workspace scope" in result.stdout
    assert searched.calls == []


def test_changed_since_on_two_names(searched, monkeypatch):
    problems = [(search_command._SHAPE_PROBLEM, "b has no files reader")]
    monkeypatch.setattr(search_command, "_changed_since_problems", lambda *a: problems)
    args = ["-c", "a", "-c", "b", "--changed-since", "HEAD"]

    _payload(*args)
    assert searched.calls == [["a", "b"]]

    problems[:] = [(search_command._REF_PROBLEM, "not a valid git ref")]
    result = _run("index", "search", "q", *args, "--json")
    assert result.exit_code == 1
    assert "not a valid git ref" in result.stdout


def test_the_next_command_repeats_every_c(searched, monkeypatch):
    seen = {}

    def capture(query, results, **kwargs):
        seen["rerun"] = shlex.join(kwargs["rerun"])
        return []

    monkeypatch.setattr(search_command, "format_search_results", capture)

    assert _run("index", "search", "q", "-c", "b", "-c", "a").exit_code == 0
    assert seen["rerun"] == "-c b -c a"


@pytest.mark.parametrize("query", [["q"], []], ids=["argument", "wizard"])
def test_a_browser_rerun_keeps_both(searched, monkeypatch, query):
    monkeypatch.setattr(prompts, "can_prompt", lambda: True)
    monkeypatch.setattr(prompts, "text", lambda *a, **kw: "q")
    monkeypatch.setattr(prompts, "select", lambda *a, **kw: pytest.fail("asked"))
    monkeypatch.setattr(search_render, "console", search_render.console)

    def browse(ctx, hits, **kwargs):
        if len(searched.calls) == 1:
            search_browser._search(ctx, "again", [])

    monkeypatch.setattr(search_browser, "browse", browse)

    result = _run("index", "search", *query, "-c", "b", "-c", "a", "-i")

    assert result.exit_code == 0, result.output
    assert searched.calls == [["b", "a"], ["b", "a"]]


def test_an_unreadable_name_is_reported_and_the_others_answer(
    searched, workspace, monkeypatch
):
    """The status scan omits a broken collection; it is in the store all the same."""
    monkeypatch.setenv("HOME", str(workspace))
    (get_collections_path(get_global_root()) / "broken").mkdir(
        parents=True, exist_ok=True
    )

    payload = _payload("-c", "a", "-c", "broken")

    assert payload["collections"] == ["a"]
    assert [(s["collection"], s["status"]) for s in payload["sources"]] == [
        ("a", "ok"),
        ("broken", "unusable"),
    ]
    assert searched.calls == [["a"]]


def test_an_unreadable_name_listed_first_does_not_crash(
    searched, workspace, monkeypatch
):
    monkeypatch.setenv("HOME", str(workspace))
    (get_collections_path(get_global_root()) / "broken").mkdir(
        parents=True, exist_ok=True
    )

    result = _run("index", "search", "q", "-c", "broken", "-c", "a")

    assert result.exception is None, result.output
    assert result.exit_code == 0
    assert searched.calls == [["a"]]
