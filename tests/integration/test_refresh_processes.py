"""Refreshing across real processes: one writer, and a server that keeps current."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterator

import pytest

from indexed.config import reload as reload_config
from tests.conftest import model_available
from tests.integration import _refresh_wire as refresh_wire

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="refresh is off on Windows"),
]

# Checked at import: the session's sandbox ``HOME`` hides the real model cache later.
_MODEL_CACHED = model_available()


@pytest.fixture
def wire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[refresh_wire.WireCollection]:
    if not _MODEL_CACHED:
        reason = "Embedding model not cached (requires all-MiniLM-L6-v2)"
        if os.environ.get("INDEXED_REQUIRE_LIVE_MODEL") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    real_hf_home = Path(
        os.environ.get("HF_HOME") or Path(os.environ["HOME"]) / ".cache" / "huggingface"
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HF_HOME", str(real_hf_home))
    monkeypatch.setenv(
        "SENTENCE_TRANSFORMERS_HOME",
        os.environ.get("SENTENCE_TRANSFORMERS_HOME") or str(real_hf_home / "hub"),
    )
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TQDM_DISABLE", "1")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(tmp_path)
    reload_config()
    yield refresh_wire.build(home, tmp_path / "harness")
    reload_config()


def _worker(wire: refresh_wire.WireCollection) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-I",
            str(wire.worker),
            f"--collections-path={wire.store}",
            f"--name={refresh_wire.COLLECTION}",
            "--interval=3600",
        ],
        env=wire.env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_two_workers_fetch_once(wire: refresh_wire.WireCollection) -> None:
    aged = wire.age()
    wire.control(delay=2)

    workers = [_worker(wire), _worker(wire)]
    outputs = [worker.communicate(timeout=120) for worker in workers]

    codes = sorted(worker.returncode for worker in workers)
    assert codes == [0, 3], outputs
    assert len(wire.fetching_processes()) == 1
    assert wire.manifest()["updatedTime"] > aged
    left = [path.name for path in (wire.store / ".indexed-refresh").iterdir()]
    assert left == [f"{refresh_wire.COLLECTION}.lock"]


#: The real server, only ticking faster.
_SERVER = """
import sys
from indexed.mcp import refresh
refresh.TICK_SECONDS = 0.2
refresh.SKIP_HOLD_SECONDS = 0.5
refresh.WORKER = ("-I", sys.argv[1])
from indexed.mcp.cli import cli_main
sys.argv = ["indexed-mcp", "run", "--no-banner"]
cli_main()
"""

QUERY = "customers charged twice card processor"


def test_server_mirrors_edits_and_deletions_and_survives_a_revoked_token(
    wire: refresh_wire.WireCollection, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    name = refresh_wire.COLLECTION
    (repo / "indexed.toml").write_text(
        f'version = 1\n\n[collections]\nuse = ["{name}"]\n'
    )
    config = tmp_path / "home" / ".indexed" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("[mcp]\nrefresh_enabled = true\n")
    server = tmp_path / "server.py"
    server.write_text(_SERVER)

    asyncio.run(asyncio.wait_for(_drive(wire, repo, server), 240))


async def _drive(wire: refresh_wire.WireCollection, repo: Path, server: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=[str(server), str(wire.worker)],
        cwd=str(repo),
        env=wire.env(),
    )
    name = refresh_wire.COLLECTION
    sidecar = wire.store / ".indexed-refresh" / f"{name}.json"

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=120.0) as session:
            await session.initialize()

            async def search(query: str = QUERY) -> dict[str, str]:
                """Document key to its matched text."""
                result = await session.call_tool("search", {"query": query})
                payload = json.loads(result.content[0].text)
                payload = payload.get("result", payload)
                assert payload["sources"][0]["refreshed_at"], payload
                return {
                    d["id"]: " ".join(h["text"] for h in d["hits"])
                    for d in payload["documents"]
                }

            async def status() -> dict:
                read_ = await session.read_resource(f"resource://collection/{name}")
                return json.loads(read_.contents[0].text)

            async def refreshed(aged: str) -> None:
                while wire.manifest()["updatedTime"] <= aged or sidecar.exists():
                    await asyncio.sleep(0.2)

            found = await search()
            assert "PAY-204" in found and "PAY-211" in await _keys(wire)
            assert (await status())["refresh"] == {
                "state": "on",
                "interval_seconds": 3600.0,
            }

            # Edit, and search while the refresh is still fetching.
            edit = {
                "PAY-204": {
                    "body": "Charged twice: the walrus gateway.",
                    "updated": "2030-01-01T00:00:00.000+0000",
                }
            }
            wire.control(edits=edit, delay=4)
            aged = wire.age()
            while not sidecar.exists():
                await asyncio.sleep(0.05)
            assert (await status())["refresh"] == {
                "state": "on",
                "interval_seconds": 3600.0,
            }, "a running refresh is not a failed one"
            assert "walrus" not in (await search())["PAY-204"]
            assert wire.manifest()["updatedTime"] == aged, "search did not wait"
            await refreshed(aged)
            assert "walrus" in (await search())["PAY-204"]

            # Delete.
            wire.control(edits=edit, deleted=["PAY-204"])
            await refreshed(wire.age())
            assert "PAY-204" not in await search()

            # Revoke: the old index keeps answering and the failure is visible.
            before = await _keys(wire)
            wire.control(revoked=True)
            aged = wire.age()
            while "401" not in _error(sidecar):
                await asyncio.sleep(0.2)
            block = (await status())["refresh"]
            assert block["consecutive_failures"] == 1, block
            assert "mock-token-value" not in json.dumps(block)
            assert block["next_attempt_at"] > block["last_attempt_at"]
            assert wire.manifest()["updatedTime"] == aged
            assert await _keys(wire) == before
            assert "PAY-211" in await search("refund pending, card has expired")

            # Recover without a restart, once the back-off has passed.
            wire.control(edits=edit, deleted=["PAY-204"])
            state = json.loads(sidecar.read_text())
            state["nextAttemptAt"] = state["lastAttemptAt"]
            sidecar.write_text(json.dumps(state))
            await refreshed(aged)
            assert (await status())["refresh"]["state"] == "on"


async def _keys(wire: refresh_wire.WireCollection) -> set[str]:
    path = wire.store / refresh_wire.COLLECTION / "sync_state.json"
    return set(json.loads(path.read_text())["tokens"])


def _error(sidecar: Path) -> str:
    try:
        return json.loads(sidecar.read_text())["error"]
    except OSError, ValueError:
        return ""
