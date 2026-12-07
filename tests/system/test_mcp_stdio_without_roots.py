"""A real stdio client that never answers `roots/list` must still get an answer.

The 0.3.0 server asked for roots and then waited forever, so the tool call never
returned and the user had nothing to report (kanban t_99333b24). This drives the
real process over pipes: initialize advertising roots, then never reply to the
server's `roots/list`. Both outcomes are asserted — the named no-scope envelope
with the one-line fix, and a configured `INDEXED_WORKSPACE` resolving the scope
without the protocol ever supplying one.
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


class RootsLessSession:
    """A minimal JSON-RPC client that advertises roots and ignores the request."""

    def __init__(self, cwd: Path, env: dict[str, str]) -> None:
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
                    # The capability that made 0.3.0 ask, and then wait.
                    "capabilities": {"roots": {"listChanged": True}},
                    "clientInfo": {"name": "roots-less", "version": "0"},
                },
            }
        )
        self._await(1, 30)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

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

    def _start(cwd: Path, extra: dict[str, str] | None = None) -> RootsLessSession:
        client = RootsLessSession(cwd, {**env, **(extra or {})})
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
