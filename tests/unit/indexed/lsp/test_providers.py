"""Exercise the language client over real stdio without an installed language server."""

from contextlib import closing
from pathlib import Path
import subprocess
import sys
from threading import Event

import pytest

from indexed.lsp import protocol
from indexed.lsp.providers import Provider, navigate_file
from indexed.protocols.developer import CheckoutContext

_PEER = """
import os
import sys
import time
sys.path.insert(0, sys.argv[1])
from protocol import read_message, write_message, response, error_response, notification

def send(frame):
    write_message(sys.stdout.buffer, frame)

history = []
while (frame := read_message(sys.stdin.buffer)) is not None:
    history.append(frame)
    method = frame.get("method")
    if method == "initialize":
        caps = {"definitionProvider": True, "positionEncoding": sys.argv[2]}
        send(response(frame["id"], {"capabilities": caps}))
    elif method == "probe":
        probe = frame["id"]
        for name in ("workspace/configuration", "workspace/workspaceFolders", "unknown"):
            send({**notification(name, {"items": [{}, {}]}), "id": name})
        send(notification("textDocument/publishDiagnostics", {"version": 7}))
    elif frame.get("id") == "unknown":
        send(response(probe, history))
    elif method == "history":
        send(response(frame["id"], history))
    elif method == "textDocument/definition":
        doc = next(m["params"]["textDocument"] for m in history if m.get("method") == "textDocument/didOpen")
        assert doc["languageId"] == "python" and doc["text"] == "x = 1" and doc["version"] == 1
        point = frame["params"]["position"]
        send(response(frame["id"], {"uri": doc["uri"], "range": {"start": point, "end": point}}))
    elif method == "error":
        send(error_response(frame["id"], -32001, "bad request"))
    elif method == "hangup":
        os.close(0)
        os.close(1)
        time.sleep(60)
    elif method == "shutdown":
        send(response(frame["id"], None))
    elif method in ("exit", "crash"):
        break
"""


@pytest.fixture
def peer(tmp_path, monkeypatch, request):
    executable = tmp_path / "language-server"
    children = []
    popen = subprocess.Popen

    def start(args, **kwargs):
        if args[0] != str(executable):
            return popen(args, **kwargs)
        assert args == [str(executable), "--stdio"]
        child = popen(
            [
                sys.executable,
                "-I",
                "-c",
                _PEER,
                str(Path(protocol.__file__).parent),
                getattr(request, "param", "utf-16"),
            ],
            **kwargs,
        )
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", start)
    yield executable, children
    for child in children:
        assert child.poll() is not None
        assert child.stdin.closed and child.stdout.closed


def test_handshake_and_bidirectional_requests(peer, tmp_path):
    executable, children = peer
    diagnostics = []
    with closing(
        Provider(executable, tmp_path, diagnostic=diagnostics.append)
    ) as provider:
        history = provider.request("probe", {})
        init, ready, settings, _, configuration, folders, unknown = history
        assert init["params"]["rootUri"] == tmp_path.as_uri()
        assert ready["method"] == "initialized"
        assert settings["method"] == "workspace/didChangeConfiguration"
        assert configuration["result"] == [None, None]
        assert folders["result"] == [{"uri": tmp_path.as_uri(), "name": tmp_path.name}]
        assert unknown["error"]["code"] == protocol.METHOD_NOT_FOUND
        assert diagnostics == [{"version": 7}]
        with pytest.raises(protocol.RpcError, match="bad request") as exc:
            provider.request("error", {})
        assert exc.value.code == -32001
    assert children[0].returncode == 0
    with pytest.raises(BrokenPipeError):
        provider.notify("initialized", {})


@pytest.mark.parametrize("timeout", [True, False])
def test_abandoned_request_cancels_only_its_own_id(peer, tmp_path, timeout):
    executable, _ = peer
    with closing(Provider(executable, tmp_path)) as provider:
        cancel = Event()
        if timeout:
            provider.timeout = 0
        else:
            cancel.set()
        with pytest.raises(protocol.RpcError) as exc:
            provider.request("block", {}, cancel)
        assert exc.value.code == -32800
        provider.timeout = 5
        blocked, cancelled, _ = provider.request("history", {})[-3:]
        assert blocked["method"] == "block"
        assert cancelled == protocol.notification(
            "$/cancelRequest", {"id": blocked["id"]}
        )


@pytest.mark.parametrize("peer", ["utf-8"], indirect=True)
def test_invalid_encoding_stops_child(peer, tmp_path):
    executable, _ = peer
    with pytest.raises(ValueError, match="UTF-16"):
        Provider(executable, tmp_path)


def test_eof_fails_pending_request(peer, tmp_path):
    executable, _ = peer
    with closing(Provider(executable, tmp_path)) as provider:
        with pytest.raises(BrokenPipeError, match="stopped"):
            provider.request("crash", {})


def test_close_after_provider_drops_pipes_while_alive(peer, tmp_path):
    executable, children = peer
    with closing(Provider(executable, tmp_path)) as provider:
        with pytest.raises(BrokenPipeError, match="stopped"):
            provider.request("hangup", {})
        assert children[0].poll() is None


def test_close_survives_bytes_a_dead_provider_never_read(peer, tmp_path):
    executable, children = peer
    provider = Provider(executable, tmp_path)
    children[0].kill()
    children[0].wait()
    children[0].stdin.write(b"unsent")
    provider.close()


def test_navigation_opens_disk_document_and_checks_capabilities(peer, tmp_path):
    executable, _ = peer
    source = tmp_path / "app.py"
    source.write_text("x = 1")
    ctx = CheckoutContext(
        "code", "repo", "tree", "main", "", ".", "1", "active", tmp_path
    )
    point = {"uri": source.as_uri(), "line": 0, "character": 0}

    def query(relation):
        return navigate_file(
            ctx,
            point,
            relation,
            executable=str(executable),
            allow=lambda path: path == source,
        )

    hit = query("definition")
    assert hit["continuation"] == "complete"
    assert hit["edges"][0]["target"]["uri"] == source.as_uri()
    assert query("references")["continuation"] == "unsupported"


def test_navigation_rechecks_head_after_response(peer, tmp_path, monkeypatch):
    executable, children = peer
    source = tmp_path / "app.py"
    source.write_text("x = 1")
    ctx = CheckoutContext(
        "code", "repo", "tree", "main", "before", ".", "1", "active", tmp_path
    )
    point = {"uri": source.as_uri(), "line": 0, "character": 0}
    revisions = iter(("before", "after", "after"))
    monkeypatch.setattr(
        "indexed.lsp.providers.head_commit", lambda root: next(revisions)
    )

    def query():
        return navigate_file(
            ctx, point, "definition", executable=str(executable), allow=lambda _: True
        )

    assert query() == {"edges": [], "continuation": "stale"}
    assert len(children) == 1
    assert query() == {"edges": [], "continuation": "stale"}
    assert len(children) == 1
