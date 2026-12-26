"""The "This line" hover section of both language servers (knowledge-graph/9)."""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from indexed.cli import composition, links_wiring
from indexed.cli import lsp as cli_lsp
from indexed.config.developer import DeveloperConfig
from indexed.lsp import protocol, semantic
from indexed.lsp.history import history_markdown
from indexed.lsp.server import LanguageServer
from tests.unit.indexed.core.trail_fixtures import World, issue, item, pull
from tests.unit.indexed.lsp.test_server import FakeBackend, _call, _initialize

pytestmark = pytest.mark.unit

RESULTS = {
    "probe": {
        "scoreKind": "l2_distance",
        "results": [
            {
                "id": "a.py",
                "url": "file:///repo/a.py",
                "matchedChunks": [
                    {
                        "score": 0.4,
                        "content": {
                            "indexedData": "def lookup():",
                            "metadata": {"start_line": 0, "end_line": 0},
                        },
                    }
                ],
            }
        ],
    }
}


def _plain(value: str) -> str:
    return re.sub(r"\\(.)", r"\1", value)


def _trail(**node: object) -> dict:
    """A two-hop payload whose pull request carries ``node`` overrides."""
    commit = "commit||" + "a" * 40
    pr = item(12)
    base = {"title": "PR 12", "url": None, "state": "merged", "status": "resolved"}
    return {
        "schema": "indexed.trail/1",
        "start": {"collection": "code", "path": "a.py", "line_start": 1},
        "nodes": {
            commit: {**base, "title": "Add", "state": "unknown"},
            pr: {**base, **node},
        },
        "hops": [{"from": pr, "relation": "merged_as", "to": commit, "proofs": []}],
        "gaps": [],
        "omitted": 0,
    }


def _world(tmp_path: Path, monkeypatch, *, merged: bool = True):
    world = World(tmp_path, monkeypatch)
    enabled = DeveloperConfig(history=True)
    monkeypatch.setattr(cli_lsp, "get_developer_config", lambda: enabled)
    sha = world.commit("Add lookup", {"a.py": "def lookup():\n    pass\n"})
    world.code()
    pr = pull(
        12,
        merge=sha if merged else None,
        commits=(sha,),
        closes=(("o/r", 7),),
        files=("a.py",),
    )
    world.collection("gh", [issue(7), pr])
    return world, sha


def _trail_for(world: World, *names: str):
    return links_wiring.make_trail_for(
        names or ("code", "gh"), str(world.store), world.repo
    )


def _hover(server: LanguageServer, path: Path, line: int = 0):
    params = {
        "textDocument": {"uri": path.as_uri()},
        "position": {"line": line, "character": 4},
    }
    answer, _ = _call(server, "textDocument/hover", params)
    assert answer is not None
    return answer["result"]


def _server(trail_for, **backend) -> LanguageServer:
    server = LanguageServer(
        FakeBackend(**backend), server_version="9", trail_for=trail_for
    )
    _initialize(server)
    return server


def test_complete_trail_links_each_hop(tmp_path, monkeypatch):
    world, sha = _world(tmp_path, monkeypatch)
    trail = _trail_for(world)((world.repo / "a.py").as_uri(), 1)

    value = history_markdown(trail, line=1, content_format="markdown")

    assert "line 1 of the saved file" in value
    assert f"(https://github.com/o/r/commit/{sha})" in value
    assert "(https://github.com/o/r/pull/12)" in value
    assert "(https://github.com/o/r/issues/7)" in value
    assert " closes " in _plain(value) and "would close" not in value


def test_unmerged_pull_request_would_close(tmp_path, monkeypatch):
    world, _ = _world(tmp_path, monkeypatch, merged=False)
    trail = _trail_for(world)((world.repo / "a.py").as_uri(), 1)

    value = _plain(history_markdown(trail, line=1, content_format="markdown"))

    assert "would close" in value and " closes " not in value


def test_gap_is_named(tmp_path, monkeypatch):
    world, _ = _world(tmp_path, monkeypatch)
    trail = _trail_for(world, "code")((world.repo / "a.py").as_uri(), 1)

    value = history_markdown(trail, line=1, content_format="markdown")

    assert "`no_pr_recorded`" in value


def test_hover_unchanged_without_history(tmp_path, monkeypatch):
    world, _ = _world(tmp_path, monkeypatch)
    path = world.repo / "a.py"
    today = _hover(_server(None, results=RESULTS), path)

    World.history(False, monkeypatch)
    disabled = _hover(_server(_trail_for(world), results=RESULTS), path)
    World.history(True, monkeypatch)
    unmanaged = _hover(
        _server(_trail_for(world), results=RESULTS), tmp_path / "elsewhere.py"
    )

    assert disabled == today
    assert unmanaged == _hover(
        _server(None, results=RESULTS), tmp_path / "elsewhere.py"
    )


def test_a_failing_trail_keeps_the_card(tmp_path):
    broken = Mock(side_effect=OSError("boom"))
    path = tmp_path / "a.py"

    assert _hover(_server(broken, results=RESULTS), path) == _hover(
        _server(None, results=RESULTS), path
    )


def test_history_follows_the_card(tmp_path):
    seen = []

    def trail_for(uri: str, line: int) -> dict:
        seen.append(line)
        return _trail()

    value = _hover(_server(trail_for, results=RESULTS), tmp_path / "a.py", 2)[
        "contents"
    ]["value"]

    assert seen == [3]  # LSP positions are zero-based
    assert value.index("**indexed**") < value.index("**This line**")


def test_history_shows_without_text_hit(tmp_path):
    for backend in ({"owning": None}, {"results": {}}):
        result = _hover(_server(lambda *_: _trail(), **backend), tmp_path / "a.py")

        assert "**This line**" in result["contents"]["value"]


def test_title_markup_is_escaped():
    title = "[x](command:run) <img src=1> **b** `c` http://evil.example\n# H\u202e"

    value = history_markdown(_trail(title=title), line=1, content_format="markdown")

    assert not re.search(r"(?<!\\)[\[\]<>`]", value.split("o/r\\#12")[1])
    assert "http://evil" not in value and "\u202e" not in value
    assert "\n# " not in value
    assert "[x](command:run)" in _plain(value)


@pytest.mark.parametrize(
    "url", ["command:run", "file:///etc/passwd", "javascript:alert(1)", "https:x"]
)
def test_non_http_url_is_not_linked(url):
    value = history_markdown(_trail(url=url), line=1, content_format="markdown")

    assert "](" not in value and url not in value


def test_url_cannot_close_its_own_link():
    trail = _trail(url="https://e.example/a) [b](command:x")

    value = history_markdown(trail, line=1, content_format="markdown")

    assert "](command" not in value and "a%29%20" in value


def test_plaintext_has_no_markup():
    trail = _trail(url="https://github.com/o/r/pull/12")

    value = history_markdown(trail, line=1, content_format="plaintext")

    assert "o/r#12 <https://github.com/o/r/pull/12>" in value
    assert "**" not in value and "\\" not in value


def test_long_gap_lists_are_cut():
    trail = _trail()
    trail["gaps"] = [
        {"at": None, "code": "links_not_built", "detail": f"d{n}", "collection": "c"}
        for n in range(20)
    ]

    value = history_markdown(trail, line=1, content_format="markdown")

    assert value.count("links_not_built") == 8
    assert "12 more" in value


@pytest.fixture
def provider(monkeypatch):
    factory = Mock()
    factory.return_value.capabilities = {"hoverProvider": True}
    monkeypatch.setattr(semantic, "Provider", factory)
    monkeypatch.setattr(semantic, "repo_toplevel", lambda root: None)
    return factory


def _semantic(tmp_path: Path, trail_for):
    server = semantic.SemanticServer(
        {"python": tmp_path / "pyright"},
        {},
        [tmp_path],
        BytesIO(),
        trail_for=trail_for,
    )
    server._request("initialize", {}, Event())
    params = {
        "textDocument": {"uri": (tmp_path / "a.py").as_uri()},
        "position": {"line": 0, "character": 0},
    }
    return server, params


@pytest.mark.parametrize(
    "contents",
    [
        {"kind": "markdown", "value": "provider says"},
        "provider says",
        [{"language": "python", "value": "provider says"}],
        None,
    ],
)
def test_provider_hover_keeps_section(tmp_path, provider, contents):
    reply = None if contents is None else {"contents": contents, "range": {}}
    provider.return_value.request.return_value = reply
    server, params = _semantic(tmp_path, lambda *_: _trail())

    result = server._request("textDocument/hover", params, Event())

    value = result["contents"]["value"]
    assert "**This line**" in value
    assert ("provider says" in value) == (contents is not None)
    assert ("range" in result) == (contents is not None)


def test_provider_hover_unchanged_without_history(tmp_path, provider):
    reply = {"contents": "provider says"}
    provider.return_value.request.return_value = reply
    server, params = _semantic(tmp_path, lambda *_: None)

    assert server._request("textDocument/hover", params, Event()) == reply


def test_dirty_buffer_skips_section(tmp_path, provider):
    provider.return_value.request.return_value = None
    (tmp_path / "a.py").write_text("x = 1\n")
    server, params = _semantic(tmp_path, lambda *_: _trail())
    uri = params["textDocument"]["uri"]

    def buffer(method: str, version: int, text: str) -> None:
        document = {"uri": uri, "version": version}
        change = (
            {"textDocument": {**document, "text": text}}
            if method == "textDocument/didOpen"
            else {"textDocument": document, "contentChanges": [{"text": text}]}
        )
        server._request(method, change, Event())

    buffer("textDocument/didOpen", 1, "x = 1\n")
    assert server._request("textDocument/hover", params, Event()) is not None
    buffer("textDocument/didChange", 2, "x = 2\n")
    assert server._request("textDocument/hover", params, Event()) is None


def test_semantic_client_format_is_used(tmp_path, provider):
    provider.return_value.request.return_value = None
    server = semantic.SemanticServer(
        {"python": tmp_path / "pyright"},
        {},
        [tmp_path],
        BytesIO(),
        trail_for=lambda *_: _trail(),
    )
    capabilities = {"textDocument": {"hover": {"contentFormat": ["plaintext"]}}}
    server._request("initialize", {"capabilities": capabilities}, Event())
    params = {
        "textDocument": {"uri": (tmp_path / "a.py").as_uri()},
        "position": {"line": 0, "character": 0},
    }

    result = server._request("textDocument/hover", params, Event())

    assert result["contents"]["kind"] == "plaintext"


def test_workspace_selection_limits_scope(tmp_path, monkeypatch):
    world, _ = _world(tmp_path, monkeypatch)
    uri = (world.repo / "a.py").as_uri()

    def reader(*scope: str):
        context = SimpleNamespace(
            selection=SimpleNamespace(scope=scope),
            collections_path=world.store,
            workspace=world.repo,
        )
        return cli_lsp.history_reader(context)

    narrow = reader("code")(uri, 1)

    assert item(12) in reader("code", "gh")(uri, 1)["nodes"]
    assert item(12) not in narrow["nodes"]
    assert reader("gh")(uri, 1) is None


def test_stale_index_is_named(tmp_path, monkeypatch):
    world, _ = _world(tmp_path, monkeypatch)
    world.commit("Change lookup", {"a.py": "def lookup():\n    return 1\n"})
    path = world.repo / "a.py"

    result = _hover(_server(_trail_for(world), owning=None), path)

    assert "`index_behind_checkout`" in result["contents"]["value"]


def test_owner_is_hashed_once_until_the_index_changes(tmp_path, monkeypatch):
    world, _ = _world(tmp_path, monkeypatch)
    uri = (world.repo / "a.py").as_uri()
    trail_for = _trail_for(world)
    calls = Mock(wraps=links_wiring.resolve_checkout)
    monkeypatch.setattr(links_wiring, "resolve_checkout", calls)

    trail_for(uri, 1)
    first = calls.call_count
    trail_for(uri, 1)
    cached = calls.call_count
    world.commit("Change lookup", {"a.py": "def lookup():\n    return 1\n"})
    stale = trail_for(uri, 1)
    world.code()
    trail_for(uri, 1)

    assert cached == first
    # Freshness is not cached: the lease still checks it on every request.
    assert "index_behind_checkout" in [gap["code"] for gap in stale["gaps"]]
    assert calls.call_count == cached + 1


def test_file_without_provider_still_gets_history(tmp_path, provider):
    (tmp_path / "notes.md").write_text("one\n")
    server, params = _semantic(tmp_path, lambda *_: _trail())
    uri = (tmp_path / "notes.md").as_uri()
    params["textDocument"] = {"uri": uri}

    result = server._request("textDocument/hover", params, Event())
    assert "**This line**" in result["contents"]["value"]
    with pytest.raises(protocol.RpcError):
        server._request("textDocument/definition", params, Event())

    document = {"uri": uri, "version": 1, "text": "unsaved\n"}
    server._request("textDocument/didOpen", {"textDocument": document}, Event())
    assert server._request("textDocument/hover", params, Event()) is None


def test_trail_for_opens_no_other_checkout(tmp_path, monkeypatch):
    world, _ = _world(tmp_path, monkeypatch)
    world.code("second")
    opened = Mock(wraps=links_wiring.engine.open_link_stores)
    monkeypatch.setattr(links_wiring.engine, "open_link_stores", opened)

    trail = _trail_for(world, "second", "code", "gh")((world.repo / "a.py").as_uri(), 1)

    # Both checkouts hold the file; the first owns it, the other adds no hop.
    assert opened.call_args.args[0] == ("second", "gh")
    assert item(12) in trail["nodes"]


def test_unmanaged_file_does_not_name_the_scope(tmp_path, monkeypatch):
    world, _ = _world(tmp_path, monkeypatch)
    names = Mock(return_value=("code", "gh"))
    monkeypatch.setattr(composition, "link_scope_names", names)
    context = SimpleNamespace(
        selection=None, collections_path=world.store, workspace=world.repo
    )
    reader = cli_lsp.history_reader(context)

    assert reader((tmp_path / "elsewhere.py").as_uri(), 1) is None
    names.assert_not_called()
    assert item(12) in reader((world.repo / "a.py").as_uri(), 1)["nodes"]


def test_file_gap_and_command_read_cleanly():
    trail = _trail()
    trail["gaps"] = [
        {
            "at": "file|local|/home/someone/repo/a.py",
            "code": "uncommitted",
            "detail": "lines 1-1: uncommitted change",
            "collection": None,
        },
        {
            "at": None,
            "code": "links_incomplete",
            "detail": "links of c are incomplete; run `indexed index remove c` "
            "then `indexed index create c`",
            "collection": "c",
        },
    ]

    value = history_markdown(trail, line=1, content_format="markdown")

    assert "/home/someone" not in _plain(value) and "at a.py" in _plain(value)
    assert "`indexed index remove c`" in value and "`indexed index create c`" in value
    assert "\\`" not in value


def test_plaintext_gap_keeps_its_remedy():
    remedy = "run `indexed index remove c` then `indexed index create c`"
    trail = _trail()
    trail["gaps"] = [
        {
            "at": None,
            "code": "links_incomplete",
            "detail": "links of c are incomplete; " + "lorem ipsum " * 8 + remedy,
            "collection": "c",
        }
    ]

    value = history_markdown(trail, line=1, content_format="plaintext")

    assert "indexed index create c" in value


def test_every_hop_shows_its_proof():
    trail = _trail()
    pull, commit = trail["hops"][0]["from"], trail["hops"][0]["to"]
    trail["hops"] = [
        {
            "from": pull,
            "relation": "merged_as",
            "to": commit,
            "proofs": [
                {
                    "kind": "api",
                    "field": "mergeCommit",
                    "locator": "https://github.com/o/r/pull/12",
                    "quote": "",
                }
            ],
        },
        {
            "from": commit,
            "relation": "mentions",
            "to": pull,
            "proofs": [
                {
                    "kind": "text",
                    "field": "message",
                    "locator": "a" * 40,
                    "quote": "see [evil](https://x.test) " + "y" * 300,
                }
            ],
        },
    ]

    markdown = history_markdown(trail, line=1, content_format="markdown")
    plain = history_markdown(trail, line=1, content_format="plaintext")

    assert "mergeCommit · [source](https://github.com/o/r/pull/12)" in markdown
    assert "mergeCommit · https://github.com/o/r/pull/12" in plain
    assert "\\[evil\\]" in markdown and "[evil](" not in markdown
    assert "commit aaaaaaa" in plain and "y" * 200 not in plain


@pytest.mark.parametrize(
    "failure",
    [
        protocol.RpcError(protocol.METHOD_NOT_FOUND, "Unsupported provider method"),
        protocol.RpcError(-32800, "Provider request cancelled or timed out"),
        BrokenPipeError("Language provider stopped"),
    ],
)
def test_failing_provider_hover_still_gets_history(tmp_path, provider, failure):
    provider.return_value.request.side_effect = failure
    server, params = _semantic(tmp_path, lambda *_: _trail())

    result = server._request("textDocument/hover", params, Event())

    assert "**This line**" in result["contents"]["value"]


@pytest.mark.parametrize("trail_for", [None, lambda *_: None])
def test_failing_hover_without_history_keeps_its_error(tmp_path, provider, trail_for):
    failure = OSError("private")
    provider.return_value.request.side_effect = failure
    server, params = _semantic(tmp_path, trail_for)

    with pytest.raises(OSError) as raised:
        server._request("textDocument/hover", params, Event())

    assert raised.value is failure


def test_failing_hover_of_a_cancelled_request_stays_cancelled(tmp_path, provider):
    cancel = Event()

    def fail(*_):
        cancel.set()
        raise protocol.RpcError(-32800, "Provider request cancelled or timed out")

    provider.return_value.request.side_effect = fail
    server, params = _semantic(tmp_path, lambda *_: _trail())

    with pytest.raises(protocol.RpcError) as raised:
        server._request("textDocument/hover", params, cancel)

    assert raised.value.code == -32800


def test_failing_hover_of_a_stale_checkout_says_so(tmp_path, provider, monkeypatch):
    provider.return_value.request.side_effect = OSError("gone")
    server, params = _semantic(tmp_path, lambda *_: _trail())
    monkeypatch.setattr(semantic, "_snapshot", Mock(side_effect=[(None, None), 1]))

    with pytest.raises(protocol.RpcError, match="Checkout changed"):
        server._request("textDocument/hover", params, Event())
