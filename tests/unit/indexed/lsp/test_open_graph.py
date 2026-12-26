"""The "open graph" code action of both language servers (knowledge-graph/10)."""

from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import stat
from threading import Event
from unittest.mock import Mock

import pytest

from indexed.config.developer import DeveloperConfig
from indexed.lsp import open_graph, protocol, semantic
from indexed.lsp.server import LanguageServer
from tests.unit.indexed.core.trail_fixtures import item
from tests.unit.indexed.lsp.test_history_hover import _trail, _trail_for, _world
from tests.unit.indexed.lsp.test_server import FakeBackend

pytestmark = pytest.mark.unit

SHOWS = {"window": {"showDocument": {"support": True}}}
KINDS = ["plain", "semantic"]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    enabled = DeveloperConfig(history=True)
    monkeypatch.setattr(open_graph, "get_developer_config", lambda: enabled)
    return home


@pytest.fixture
def provider(monkeypatch):
    factory = Mock()
    factory.return_value.capabilities = {"hoverProvider": True}
    monkeypatch.setattr(semantic, "Provider", factory)
    monkeypatch.setattr(semantic, "repo_toplevel", lambda root: None)
    return factory


class _Client(BytesIO):
    """A client that answers only once it has been asked to show the page."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = Event()
        self.answer_at = -1
        self.writer = BytesIO()
        write = self.writer.write

        def record(data: bytes) -> int:
            if b"window/showDocument" in data:
                self.asked.set()
            return write(data)

        self.writer.write = record

    def readline(self, *args) -> bytes:
        if self.tell() == self.answer_at:
            self.asked.wait(10)
        return super().readline(*args)


def _frame(method: str, params: object, request_id: object = None) -> dict:
    frame = {"jsonrpc": "2.0", "method": method, "params": params}
    return frame if request_id is None else {**frame, "id": request_id}


def _session(kind: str, root: Path, trail_for, frames: list[dict], capabilities=SHOWS):
    """Every frame a server writes for ``initialize`` followed by ``frames``."""
    reader = _Client()
    writer = reader.writer
    start = _frame("initialize", {"capabilities": capabilities}, 1)
    for frame in (start, *frames):
        if "method" not in frame and reader.answer_at < 0:
            reader.answer_at = reader.tell()
        protocol.write_message(reader, frame)
    reader.seek(0)
    if kind == "plain":
        LanguageServer(FakeBackend(), server_version="9", trail_for=trail_for).serve(
            reader, writer
        )
    else:
        semantic.SemanticServer(
            {"python": root / "pyright"}, {}, [root], writer, trail_for=trail_for
        ).serve(reader)
    writer.seek(0)
    return list(iter(lambda: protocol.read_message(writer), None))


def _command(uri: str, line: object = 1, request_id: int = 2) -> dict:
    params = {"command": "indexed.openGraph", "arguments": [uri, line]}
    return _frame("workspace/executeCommand", params, request_id)


def _actions(uri: str, **context: object) -> dict:
    position = {"line": 2, "character": 0}
    params = {
        "textDocument": {"uri": uri},
        "range": {"start": position, "end": position},
        "context": {"diagnostics": [], **context},
    }
    return _frame("textDocument/codeAction", params, 3)


def _by_id(frames: list[dict], request_id: int) -> dict:
    return next(f for f in frames if f.get("id") == request_id and "method" not in f)


def _sent(frames: list[dict], method: str) -> list[dict]:
    return [f for f in frames if f.get("method") == method]


def _history_off() -> DeveloperConfig:
    return DeveloperConfig(history=False)


def _invalid_history() -> DeveloperConfig:
    raise ValueError("developer.history is not a boolean")


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("capabilities", "has_trail", "config"),
    [
        pytest.param({}, True, None, id="without_show_document"),
        pytest.param(
            {"window": {"showDocument": {"support": False}}},
            True,
            None,
            id="show_document_unsupported",
        ),
        pytest.param(SHOWS, False, None, id="without_a_trail"),
        pytest.param(SHOWS, True, _history_off, id="history_off"),
        pytest.param(SHOWS, True, _invalid_history, id="invalid_history_setting"),
    ],
)
def test_not_advertised(
    tmp_path, monkeypatch, provider, kind, capabilities, has_trail, config
):
    if config:
        monkeypatch.setattr(open_graph, "get_developer_config", config)
    uri = (tmp_path / "a.py").as_uri()
    trail_for = (lambda *_: _trail()) if has_trail else None

    frames = _session(
        kind, tmp_path, trail_for, [_command(uri), _actions(uri)], capabilities
    )

    advertised = _by_id(frames, 1)["result"]["capabilities"]
    assert "executeCommandProvider" not in advertised
    assert "codeActionProvider" not in advertised
    assert "error" in _by_id(frames, 2) and "error" in _by_id(frames, 3)
    assert not _sent(frames, "window/showDocument")


@pytest.mark.parametrize("kind", KINDS)
def test_action_is_offered_for_the_line(tmp_path, provider, kind):
    uri = (tmp_path / "a.py").as_uri()
    frames = _session(kind, tmp_path, lambda *_: _trail(), [_actions(uri)])

    advertised = _by_id(frames, 1)["result"]["capabilities"]
    assert advertised["executeCommandProvider"] == {"commands": ["indexed.openGraph"]}
    assert advertised["codeActionProvider"] is True
    [action] = _by_id(frames, 3)["result"]
    assert action["command"] == "indexed.openGraph"
    assert action["arguments"] == [uri, 3]
    provider.return_value.request.assert_not_called()


@pytest.mark.parametrize("kind", KINDS)
def test_action_is_not_offered_unasked_or_without_history(
    tmp_path, provider, monkeypatch, kind
):
    uri = (tmp_path / "a.py").as_uri()
    only = [_actions(uri, only=["source.organizeImports"])]
    frames = _session(kind, tmp_path, lambda *_: _trail(), only)
    assert _by_id(frames, 3)["result"] == []

    # Switched off after `initialize`: advertised, but no longer offered.
    configs = iter([DeveloperConfig(history=True), DeveloperConfig(history=False)])
    monkeypatch.setattr(open_graph, "get_developer_config", lambda: next(configs))
    frames = _session(kind, tmp_path, lambda *_: _trail(), [_actions(uri)])
    assert _by_id(frames, 3)["result"] == []


def _delegated(tmp_path: Path, provider, capabilities: dict) -> list:
    edit = {"changes": {}}
    provider.return_value.capabilities = {
        "codeActionProvider": {"codeActionKinds": ["quickfix"]}
    }
    provider.return_value.request.return_value = [{"title": "fix", "edit": edit}]
    uri = (tmp_path / "a.py").as_uri()
    document = {"uri": uri, "version": 1, "text": "x = 1\n"}
    (tmp_path / "a.py").write_text("x = 1\n")
    frames = _session(
        "semantic",
        tmp_path,
        lambda *_: _trail(),
        [
            _frame("textDocument/didOpen", {"textDocument": document}),
            _actions(uri),
        ],
        capabilities,
    )
    return _by_id(frames, 3)["result"]


def test_delegated_actions_are_kept(tmp_path, provider):
    previews = {"documentChanges": True, "changeAnnotationSupport": {}}
    reviewed = {**SHOWS, "workspace": {"workspaceEdit": previews}}

    titles = [a["title"] for a in _delegated(tmp_path, provider, reviewed)]

    assert titles == ["fix", "indexed: open graph for this line"]


def test_provider_actions_need_edit_previews(tmp_path, provider):
    titles = [a["title"] for a in _delegated(tmp_path, provider, SHOWS)]

    assert titles == ["indexed: open graph for this line"]
    provider.return_value.request.assert_not_called()


@pytest.mark.parametrize("kind", KINDS)
def test_command_writes_html_and_shows_it(tmp_path, monkeypatch, provider, home, kind):
    world, _ = _world(tmp_path, monkeypatch)
    uri = (world.repo / "a.py").as_uri()

    frames = _session(kind, world.repo, _trail_for(world), [_command(uri)])

    assert _by_id(frames, 2)["result"] is None
    [show] = _sent(frames, "window/showDocument")
    assert show["params"]["external"] is True
    [page] = (home / ".indexed" / "data" / "caches" / "graphs").glob("*.html")
    assert show["params"]["uri"] == page.as_uri()
    assert item(12).split("|")[-1] in page.read_text(encoding="utf-8")
    assert stat.S_IMODE(page.stat().st_mode) == 0o600
    assert stat.S_IMODE(page.parent.stat().st_mode) == 0o700
    assert not list(world.repo.rglob("*.html"))


@pytest.mark.parametrize("kind", KINDS)
def test_client_reply_produces_no_frame(tmp_path, provider, kind):
    uri = (tmp_path / "a.py").as_uri()
    reply = {"jsonrpc": "2.0", "id": "indexed/show/1", "result": {"success": True}}
    stray = {"jsonrpc": "2.0", "id": 77, "error": {"code": 1, "message": "no"}}
    before = _session(kind, tmp_path, lambda *_: _trail(), [_command(uri)])

    after = _session(kind, tmp_path, lambda *_: _trail(), [_command(uri), reply, stray])

    assert _sent(before, "window/showDocument")[0]["id"] == "indexed/show/1"
    assert len(after) == len(before)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "outcome",
    [{"result": {"success": False}}, {"error": {"code": -32601, "message": "no"}}],
)
def test_refused_document_names_the_path(tmp_path, provider, kind, outcome):
    uri = (tmp_path / "a.py").as_uri()
    reply = {"jsonrpc": "2.0", "id": "indexed/show/1", **outcome}

    frames = _session(kind, tmp_path, lambda *_: _trail(), [_command(uri), reply])

    [show] = _sent(frames, "window/showDocument")
    [message] = _sent(frames, "window/showMessage")
    path = show["params"]["uri"].removeprefix("file://")
    assert path in message["params"]["message"]


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_to_draw_is_a_message(tmp_path, provider, kind):
    uri = (tmp_path / "a.py").as_uri()

    def broken(*_):
        raise OSError("private")

    for trail_for in (lambda *_: None, broken):
        frames = _session(kind, tmp_path, trail_for, [_command(uri)])

        assert _by_id(frames, 2)["result"] is None
        [message] = _sent(frames, "window/showMessage")
        assert "a.py" in message["params"]["message"]
        assert "private" not in message["params"]["message"]
        assert not _sent(frames, "window/showDocument")


@pytest.mark.parametrize("kind", KINDS)
def test_bad_arguments_are_invalid_params(tmp_path, provider, kind):
    uri = (tmp_path / "a.py").as_uri()
    other = _frame("workspace/executeCommand", {"command": "rm", "arguments": []}, 2)

    for request in (
        _command(uri, 0),
        _command(uri, True),
        _command("", 1),
        other,
    ):
        frames = _session(kind, tmp_path, lambda *_: _trail(), [request])

        assert _by_id(frames, 2)["error"]["code"] == protocol.INVALID_PARAMS


def test_semantic_command_stays_in_the_workspace(tmp_path, provider):
    root = tmp_path / "root"
    root.mkdir()
    seen = []

    frames = _session(
        "semantic",
        root,
        lambda *args: seen.append(args),
        [_command((tmp_path / "a.py").as_uri())],
    )

    assert _by_id(frames, 2)["error"]["code"] == protocol.INVALID_PARAMS
    assert not seen


def test_semantic_dirty_buffer_is_not_drawn(tmp_path, provider):
    (tmp_path / "a.py").write_text("x = 1\n")
    uri = (tmp_path / "a.py").as_uri()
    server = semantic.SemanticServer(
        {"python": tmp_path / "pyright"},
        {},
        [tmp_path],
        writer := BytesIO(),
        trail_for=lambda *_: _trail(),
    )
    server._request("initialize", {"capabilities": SHOWS}, Event())
    document = {"uri": uri, "version": 1, "text": "x = 2\n"}
    server._request("textDocument/didOpen", {"textDocument": document}, Event())

    assert (
        server._request("textDocument/codeAction", _actions(uri)["params"], Event())
        == []
    )
    assert (
        server._request("workspace/executeCommand", _command(uri)["params"], Event())
        is None
    )

    writer.seek(0)
    sent = protocol.read_message(writer)
    assert sent["method"] == "window/showMessage"
    assert "Save" in sent["params"]["message"]


def test_provider_without_code_actions_is_not_asked(tmp_path, provider):
    previews = {"documentChanges": True, "changeAnnotationSupport": {}}
    reviewed = {**SHOWS, "workspace": {"workspaceEdit": previews}}
    provider.return_value.request.side_effect = protocol.RpcError(-32601, "no")
    uri = (tmp_path / "a.py").as_uri()

    frames = _session(
        "semantic", tmp_path, lambda *_: _trail(), [_actions(uri)], reviewed
    )

    assert [a["command"] for a in _by_id(frames, 3)["result"]] == ["indexed.openGraph"]


def test_only_the_newest_pages_are_kept(home):
    opener = open_graph.GraphOpener(lambda *_: _trail(), lambda frame: None)
    directory = home / ".indexed" / "data" / "caches" / "graphs"
    directory.mkdir(parents=True)
    for number in range(25):
        page = directory / f"trail-old{number:02}.html"
        page.write_text("old")
        os.utime(page, (number, number))

    opener.open("file:///a.py", 1)

    kept = sorted(p.name for p in directory.iterdir())
    assert len(kept) == 20
    assert [n for n in kept if "old" in n] == [
        f"trail-old{number:02}.html" for number in range(6, 25)
    ]


def test_a_page_that_cannot_be_removed_is_ignored(home, monkeypatch):
    sent = []
    opener = open_graph.GraphOpener(lambda *_: _trail(), sent.append)
    directory = home / ".indexed" / "data" / "caches" / "graphs"
    directory.mkdir(parents=True)
    for number in range(20):
        (directory / f"trail-old{number:02}.html").write_text("old")
        os.utime(directory / f"trail-old{number:02}.html", (number, number))
    unlink = Path.unlink

    def refuse(path, **kwargs):
        if path.suffix == ".html":
            raise OSError("busy")
        unlink(path, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)

    opener.open("file:///a.py", 1)

    assert [f["method"] for f in sent] == ["window/showDocument"]


@pytest.mark.parametrize("kind", KINDS)
def test_unencodable_uri_is_refused(tmp_path, provider, kind):
    uri = (tmp_path / "a.py").as_uri() + "\ud800"
    reader, writer = BytesIO(), BytesIO()
    frames = [
        _frame("initialize", {"capabilities": SHOWS}, 1),
        _command(uri),
        _actions(uri),
        _frame("shutdown", None, 4),
    ]
    for frame in frames:
        # ASCII escapes, as a client may send a lone surrogate.
        body = json.dumps(frame).encode("ascii")
        reader.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
    reader.seek(0)
    if kind == "plain":
        LanguageServer(
            FakeBackend(), server_version="9", trail_for=lambda *_: _trail()
        ).serve(reader, writer)
    else:
        semantic.SemanticServer(
            {"python": tmp_path / "pyright"},
            {},
            [tmp_path],
            writer,
            trail_for=lambda *_: _trail(),
        ).serve(reader)
    writer.seek(0)
    replies = list(iter(lambda: protocol.read_message(writer), None))

    assert _by_id(replies, 2)["error"]["code"] == protocol.INVALID_PARAMS
    third = _by_id(replies, 3)
    assert (
        third.get("result") == [] or third["error"]["code"] == protocol.INVALID_PARAMS
    )
    assert _by_id(replies, 4)["result"] is None


def test_setting_broken_mid_session_offers_no_action(monkeypatch):
    opener = open_graph.GraphOpener(lambda *_: None, Mock())
    opener.enabled = True

    def invalid():
        raise ValueError("bad")

    monkeypatch.setattr(open_graph, "get_developer_config", invalid)
    params = {
        "textDocument": {"uri": "file:///a.py"},
        "range": {"start": {"line": 0}},
    }

    assert opener.actions(params) == []
