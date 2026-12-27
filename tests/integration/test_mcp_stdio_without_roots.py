"""Real stdio clients and the scope sources that must work without roots.

The 0.3.0 server asked for roots and then waited forever, so the tool call never
returned and the user had nothing to report (kanban t_99333b24). This drives the
real process over pipes: initialize advertising roots, then never reply to the
server's `roots/list`. Both outcomes are asserted — the named no-scope envelope
with the one-line fix, and a configured `INDEXED_WORKSPACE` resolving the scope
without the protocol ever supplying one. A client that does not advertise roots
searches the global store instead.

The third case answers `roots/list` instead of ignoring it, with
`INDEXED_WORKSPACE` naming a different repository: the env line is the
installer's default for clients the protocol cannot place, never a lock on a
roots-capable client (#345).
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import pytest


class StdioSession:
    """A minimal JSON-RPC client that advertises roots.

    With ``roots=None`` it ignores the server's ``roots/list`` request (the
    roots-less case); with a list of root dicts it answers it.
    """

    def __init__(
        self,
        cwd: Path,
        env: dict[str, str],
        roots: list[dict[str, str]] | None = None,
        capabilities: dict[str, Any] | None = None,
    ) -> None:
        self._roots = roots
        # The capability that made 0.3.0 ask, and then wait.
        self._capabilities = (
            {"roots": {"listChanged": True}} if capabilities is None else capabilities
        )
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "indexed.cli.app",
                "mcp",
                "run",
                "--no-banner",
                "--log-level",
                "ERROR",
            ],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._lines: "queue.Queue[str]" = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self._next_id = 1

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            if line.strip():
                self._lines.put(line.strip())

    def _send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def _await(self, request_id: int, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                message = json.loads(self._lines.get(timeout=0.05))
            except queue.Empty:
                continue
            if message.get("method") == "roots/list":
                # The server's per-request scope probe. Answer it when this
                # client has roots; ignore it when it is the roots-less case.
                if self._roots is not None:
                    self._send(
                        {
                            "jsonrpc": "2.0",
                            "id": message["id"],
                            "result": {"roots": self._roots},
                        }
                    )
                continue
            if message.get("id") == request_id:
                return message
        raise AssertionError(f"no reply to request {request_id} within {timeout}s")

    def start(self) -> None:
        self._send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": self._capabilities,
                    "clientInfo": {"name": "roots-less", "version": "0"},
                },
            }
        )
        self._await(1, 30)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def tool_schemas(self) -> dict[str, dict[str, Any]]:
        request_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": request_id, "method": "tools/list"})
        tools = self._await(request_id, 5)["result"]["tools"]
        return {tool["name"]: tool["inputSchema"] for tool in tools}

    def call(
        self, name: str, arguments: dict[str, Any], timeout: float = 5.0
    ) -> dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        started = time.monotonic()
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        reply = self._await(request_id, timeout)
        return {"reply": reply, "elapsed": time.monotonic() - started}

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait(timeout=10)


def _payload(reply: dict[str, Any]) -> dict[str, Any]:
    result = reply["result"]
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    return json.loads(result["content"][0]["text"])


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A throwaway HOME and a client that never answers `roots/list`."""
    home = tmp_path / "home"
    home.mkdir()
    real_hf_home = Path(
        os.environ.get("HF_HOME") or Path(os.environ["HOME"]) / ".cache" / "huggingface"
    )
    env = {
        **os.environ,
        "HOME": str(home),
        "HF_HOME": str(real_hf_home),
        "TQDM_DISABLE": "1",
    }
    # The installer writes exactly this; it must be enough on its own.
    env.pop("INDEXED_WORKSPACE", None)

    def _start(
        cwd: Path,
        extra: dict[str, str] | None = None,
        roots: list[dict[str, str]] | None = None,
        capabilities: dict[str, Any] | None = None,
    ) -> StdioSession:
        client = StdioSession(cwd, {**env, **(extra or {})}, roots, capabilities)
        client.start()
        return client

    yield home, _start


def test_a_roots_less_client_gets_the_named_error_within_a_second(
    tmp_path: Path, session: Any
) -> None:
    home, start = session
    empty = tmp_path / "empty"
    empty.mkdir()
    client = start(empty)
    try:
        search = client.call("search", {"query": "anything"})
        collection = client.call(
            "search_collection", {"collection": "docs", "query": "anything"}
        )
    finally:
        client.close()

    for outcome in (search, collection):
        payload = _payload(outcome["reply"])
        assert payload["type"] == "NoRequestScopeError", payload
        assert "INDEXED_WORKSPACE" in payload["error"]
        assert "--workspace" in payload["error"]
        # "About a second": the roots wait, the walk, and the envelope.
        assert outcome["elapsed"] < 2.0, outcome["elapsed"]


def test_a_client_without_the_roots_capability_searches_the_global_store(
    tmp_path: Path, session: Any
) -> None:
    _, start = session
    empty = tmp_path / "empty"
    empty.mkdir()
    client = start(empty, capabilities={})
    try:
        outcome = client.call("search", {"query": "anything"})
    finally:
        client.close()

    payload = _payload(outcome["reply"])
    assert payload["scope"]["kind"] == "global_store", payload
    assert payload["documents"] == []
    assert outcome["elapsed"] < 2.0, outcome["elapsed"]


def test_a_plugin_bundle_is_never_the_scope(tmp_path: Path, session: Any) -> None:
    """The installed plugin ships indexed's own ``indexed.toml`` (t_df2ea677).

    A roots-less client started in the plugin cache used to get ``wiki``,
    ``issues`` and ``code`` — indexed's own corpus — with no warning. The
    process must ignore that definition, not serve it.
    """
    home, start = session
    bundle = tmp_path / "plugins" / "cache" / "indexed" / "indexed" / "abc123"
    (bundle / ".claude-plugin").mkdir(parents=True)
    (bundle / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "indexed"}', encoding="utf-8"
    )
    (bundle / "indexed.toml").write_text(
        'version = 1\n\n[collections]\nuse = ["wiki", "issues", "code"]\n',
        encoding="utf-8",
    )
    client = start(bundle, capabilities={})
    try:
        outcome = client.call("search", {"query": "changelog"})
    finally:
        client.close()

    payload = _payload(outcome["reply"])
    # The user's (empty) global store answered, not the bundle's selection.
    assert payload["scope"]["kind"] == "global_store", payload
    assert payload["sources"] == []
    assert outcome["elapsed"] < 2.0, outcome["elapsed"]


def test_indexed_workspace_answers_the_same_roots_less_client(
    tmp_path: Path, session: Any
) -> None:
    home, start = session
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "indexed.toml").write_text(
        'version = 1\n\n[collections]\nuse = ["docs"]\n', encoding="utf-8"
    )
    empty = tmp_path / "empty"
    empty.mkdir()
    client = start(empty, {"INDEXED_WORKSPACE": str(repo)})
    try:
        outcome = client.call("search", {"query": "anything"})
    finally:
        client.close()

    payload = _payload(outcome["reply"])
    assert payload.get("type") != "NoRequestScopeError", payload
    # The scope resolved from the repository definition, not from the protocol:
    # "docs" is declared (the store has no such collection, so it is `missing`).
    assert payload["schema"] == "indexed.search/1"
    assert [source["collection"] for source in payload["sources"]] == ["docs"]
    assert outcome["elapsed"] < 2.0, outcome["elapsed"]


def test_answered_roots_beat_the_installer_env(tmp_path: Path, session: Any) -> None:
    """The #345 regression through the real process (#434 rework).

    Repo A selects ``wiki``, repo B selects ``issues``. The client answers
    ``roots/list`` with B while the server's environment names A — the install
    was run in A. The answer must come from B's definition: the env line is a
    default for clients the protocol cannot place, never a lock on a client
    that answers roots.
    """
    home, start = session
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    for repo, name in ((repo_a, "wiki"), (repo_b, "issues")):
        repo.mkdir()
        (repo / "indexed.toml").write_text(
            f'version = 1\n\n[collections]\nuse = ["{name}"]\n', encoding="utf-8"
        )
    empty = tmp_path / "empty"
    empty.mkdir()
    client = start(
        empty,
        {"INDEXED_WORKSPACE": str(repo_a)},
        roots=[{"uri": repo_b.resolve().as_uri(), "name": repo_b.name}],
    )
    try:
        outcome = client.call("search", {"query": "anything"})
    finally:
        client.close()

    payload = _payload(outcome["reply"])
    assert payload.get("type") != "NoRequestScopeError", payload
    # B's selection, not the env's A: the protocol answered, so it decides.
    assert payload["schema"] == "indexed.search/1"
    assert [source["collection"] for source in payload["sources"]] == ["issues"]


def test_workspace_selects_one_linked_worktree_per_request(
    tmp_path: Path, session: Any
) -> None:
    from scripts.developer_eval_workflows import _seed

    _, start = session
    main, linked, outside = tmp_path / "main", tmp_path / "topic", tmp_path / "outside"
    _seed(main, dict(os.environ))
    subprocess.run(
        ["git", "worktree", "add", "-q", str(linked), "topic"], cwd=main, check=True
    )
    outside.mkdir()
    for repo in (main, linked, outside):
        (repo / "indexed.toml").write_text(
            f'version = 1\n[collections]\nuse = ["{repo.name}"]\n', encoding="utf-8"
        )
    client = start(
        outside,
        {"INDEXED_WORKSPACE": str(outside)},
        roots=[
            {"uri": repo.resolve().as_uri(), "name": repo.name}
            for repo in (main, linked)
        ],
    )

    def search(**kwargs: str) -> dict:
        return _payload(client.call("search", {"query": "lookup", **kwargs})["reply"])

    try:
        schemas = client.tool_schemas()
        for name in (
            "search",
            "search_collection",
            "expand",
            "search_history",
            "open_history",
            "navigate",
        ):
            schema = schemas[name]
            assert "workspace" in schema["properties"], name
            assert "workspace" not in schema.get("required", []), name
        assert search()["type"] == "AmbiguousRequestScopeError"
        for repo in (main, linked, main):
            payload = search(workspace=str(repo.resolve()))
            assert [s["collection"] for s in payload["sources"]] == [repo.name], payload
        denied = search(workspace=str(outside.resolve()))
        assert denied["type"] == "NoRequestScopeError", denied
        assert "sources" not in denied and "documents" not in denied
        assert search()["type"] == "AmbiguousRequestScopeError"
    finally:
        client.close()
