"""Semantic LSP contracts with a local, scripted provider and real wire framing."""

from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import Mock, call

import pytest

from indexed.lsp import protocol, semantic


@pytest.fixture
def provider(monkeypatch):
    factory = Mock()
    factory.return_value.capabilities = {
        "hoverProvider": True,
        "renameProvider": {"prepareProvider": True, "workDoneProgress": True},
        "codeActionProvider": True,
    }
    monkeypatch.setattr(semantic, "Provider", factory)
    monkeypatch.setattr(semantic, "repo_toplevel", lambda root: None)
    return factory


def frames(stream):
    stream.seek(0)
    return list(iter(lambda: protocol.read_message(stream), None))


def test_stdio_lifecycle_and_recovery(provider, tmp_path):
    reader, writer = BytesIO(), BytesIO()
    server = semantic.SemanticServer(
        {"python": tmp_path / "pyright"}, {}, [tmp_path], writer
    )
    doc = {"textDocument": {"uri": (tmp_path / "a.py").as_uri()}}
    provider.return_value.request.side_effect = [OSError("private"), {"contents": "ok"}]
    requests = [
        ("shutdown", {}),
        ("initialize", {}),
        ("initialize", {}),
        ("unknown", {}),
        ("textDocument/didOpen", doc),
        ("textDocument/rename", doc),
        ("textDocument/hover", doc),
        ("textDocument/hover", doc),
        ("shutdown", {}),
        ("workspace/symbol", {}),
    ]
    for i, (method, params) in enumerate(requests):
        protocol.write_message(
            reader, {**protocol.notification(method, params), "id": i}
        )
    protocol.write_message(reader, protocol.notification("exit"))
    reader.seek(0)
    assert server.serve(reader) == 0
    replies = {frame["id"]: frame for frame in frames(writer)}
    caps = replies[1]["result"]["capabilities"]
    assert caps["hoverProvider"] and "renameProvider" not in caps
    assert replies[7]["result"] == {"contents": "ok"}
    assert replies[8]["result"] is None
    assert {i: r["error"]["code"] for i, r in replies.items() if "error" in r} == {
        0: protocol.SERVER_NOT_INITIALIZED,
        2: protocol.INVALID_REQUEST,
        3: protocol.METHOD_NOT_FOUND,
        4: protocol.INVALID_PARAMS,
        5: protocol.METHOD_NOT_FOUND,
        6: protocol.INTERNAL_ERROR,
        9: protocol.INVALID_PARAMS,
    }
    assert "private" not in replies[6]["error"]["message"]
    provider.return_value.close.assert_called_once_with()


def test_malformed_stream_recovers_until_fatal_header(tmp_path):
    writer = BytesIO()
    reader = BytesIO(
        b"Content-Length: 1\r\n\r\n!"
        b"Content-Length: 2\r\n\r\n{}"
        b"Content-Length: ?\r\n\r\n"
    )
    assert semantic.SemanticServer({}, {}, [tmp_path], writer).serve(reader) == 1
    assert [r["error"]["code"] for r in frames(writer)] == [
        protocol.PARSE_ERROR,
        protocol.INVALID_REQUEST,
        protocol.PARSE_ERROR,
    ]


def test_bad_root_rolls_back_and_missing_provider_is_reported(tmp_path, provider):
    writer = BytesIO()
    server = semantic.SemanticServer(
        {"python": tmp_path / "pyright"}, {}, [tmp_path], writer
    )
    for folder in (tmp_path.parent, tmp_path / "nested"):
        folders = [{"uri": path.as_uri()} for path in (tmp_path, folder)]
        with pytest.raises(ValueError):
            server._request("initialize", {"workspaceFolders": folders}, Event())
    assert provider.return_value.close.call_count == 2
    provider.side_effect = OSError("not installed")
    with pytest.raises(protocol.RpcError, match="No language provider"):
        server._request("initialize", {}, Event())
    assert "python provider unavailable" in frames(writer)[0]["params"]["message"]


@pytest.fixture
def session(tmp_path, provider):
    server = semantic.SemanticServer(
        {"python": tmp_path / "pyright"},
        {"python": tmp_path / "ruff"},
        [tmp_path],
        BytesIO(),
    )
    caps = {
        "textDocument": {"publishDiagnostics": {}},
        "workspace": {
            "workspaceEdit": {"documentChanges": True, "changeAnnotationSupport": {}}
        },
    }
    with server.stack:
        result = server._request("initialize", {"capabilities": caps}, Event())
        assert result["capabilities"]["renameProvider"] == {"prepareProvider": True}
        uri = (tmp_path / "file.py").as_uri()
        server._request(
            "textDocument/didOpen",
            {"textDocument": {"uri": uri, "text": "abc", "version": 1}},
            Event(),
        )
        yield server, uri


def test_full_sync_and_diagnostics_follow_live_version(session, provider, tmp_path):
    server, uri = session
    notify = provider.return_value.notify
    publish = provider.call_args.kwargs["diagnostic"]
    doc = {"textDocument": {"uri": uri, "version": 2}}
    changed = {**doc, "contentChanges": [{"text": "new"}]}
    for invalid in (
        {**doc, "contentChanges": []},
        {**doc, "contentChanges": [{"text": "partial", "range": {}}]},
        {**doc, "contentChanges": [{"text": 123}]},
    ):
        server._request("textDocument/didChange", invalid, Event())
    server._request(
        "textDocument/didOpen",
        {"textDocument": {"uri": uri, "text": "duplicate", "version": 2}},
        Event(),
    )
    server._request("textDocument/didChange", changed, Event())
    server._request("textDocument/didChange", changed, Event())
    server._request("textDocument/didSave", doc, Event())
    diagnostic = {"uri": uri, "version": 2, "diagnostics": [{"message": "warning"}]}
    publish({**diagnostic, "version": 1})
    publish({**diagnostic, "diagnostics": [{"targetUri": tmp_path.parent.as_uri()}]})
    publish(diagnostic)
    server._request("textDocument/didClose", doc, Event())
    publish(diagnostic)
    server._request("textDocument/didChange", changed, Event())
    assert notify.call_args_list[1:] == [
        call("textDocument/didChange", changed),
        call("textDocument/didSave", doc),
        call("textDocument/didClose", doc),
    ]
    assert [r["params"] for r in frames(server.writer)] == [
        diagnostic,
        {"uri": uri, "diagnostics": []},
    ]


def test_results_must_belong_to_current_checkout(
    session, provider, tmp_path, monkeypatch
):
    server, uri = session
    request = provider.return_value.request
    doc = {"textDocument": {"uri": uri}}
    local = {"location": {"uri": uri}}
    foreign = {"location": {"uri": tmp_path.parent.as_uri()}}
    request.return_value = [local, foreign]
    assert server._request("workspace/symbol", {}, Event()) == [local]
    with pytest.raises(ValueError):
        server._request("textDocument/definition", doc, Event())
    with pytest.raises(ValueError, match="owning workspace"):
        server._request(
            "textDocument/hover", {"textDocument": foreign["location"]}, Event()
        )
    with pytest.raises(protocol.RpcError, match="Provider unavailable"):
        server._request(
            "textDocument/hover",
            {"item": {"uri": (tmp_path / "a.ts").as_uri()}},
            Event(),
        )
    with pytest.raises(protocol.RpcError, match="Stale document"):
        server._request(
            "textDocument/hover", {"textDocument": {"uri": uri, "version": 0}}, Event()
        )
    cancelled = Event()
    cancelled.set()
    with pytest.raises(protocol.RpcError, match="Cancelled"):
        server._request("textDocument/hover", doc, cancelled)
    snapshots = iter([(None, None), ("new", "main")])
    monkeypatch.setattr(semantic, "_snapshot", lambda root: next(snapshots))
    with pytest.raises(protocol.RpcError, match="Checkout changed"):
        server._request("textDocument/hover", doc, Event())


def test_client_must_review_edits_and_cannot_execute_commands(session, provider):
    server, uri = session
    doc = {"textDocument": {"uri": uri}}
    point = {"line": 0, "character": 0}
    edit = {
        "changes": {uri: [{"range": {"start": point, "end": point}, "newText": "x"}]}
    }
    provider.return_value.request.side_effect = [
        edit,
        [{"title": "review", "edit": edit}, {"edit": edit, "command": "run"}],
    ]
    preview = server._request("textDocument/rename", doc, Event())
    assert preview["changeAnnotations"]["review"]["needsConfirmation"]
    assert preview["documentChanges"][0]["textDocument"] == {"uri": uri, "version": 1}
    assert server._request("textDocument/codeAction", doc, Event()) == [
        {"title": "review", "edit": preview}
    ]


def test_format_uses_unsaved_text_and_utf16_bounds(session, monkeypatch):
    server, uri = session
    doc = {"textDocument": {"uri": uri, "version": 2}}
    server._request(
        "textDocument/didChange",
        {**doc, "contentChanges": [{"text": "a\n😀"}]},
        Event(),
    )
    run = Mock(return_value=Mock(stdout="b"))
    monkeypatch.setattr(semantic.subprocess, "run", run)
    (edit,) = server._request("textDocument/formatting", doc, Event())
    assert run.call_args.kwargs["input"] == "a\n😀"
    assert "--isolated" in run.call_args.args[0]
    assert edit["range"]["end"] == {"line": 1, "character": 2}
    assert edit["newText"] == "b"
    run.return_value.stdout = "a\n😀"
    assert server._request("textDocument/formatting", doc, Event()) == []
    with pytest.raises(ValueError, match="absolute path"):
        semantic._format(Path("relative"), Path("a.py"), "abc")
