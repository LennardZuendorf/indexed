"""System smoke: MCP v2 search driven OUT-OF-PROCESS over real stdio
(core-v2/8, R4 + tech.md "MCP: v2 e2e MUST run out-of-process").

The in-process FastMCP client + llama-index + torch SEGFAULTS (exit 139 —
verified in PR #86 and recorded in tech.md/research.md), so this test spawns the
real ``indexed-mcp`` server as a SEPARATE subprocess over stdio and drives one
v2 search through it with the low-level ``mcp`` stdio client. It is a smoke test
by design: one round trip proving a v2 collection is searchable through the
agent-facing MCP surface end to end.

Storage: the collection lives in an isolated GLOBAL store (``$HOME/.indexed``),
``indexed.toml`` at the repository root selects it, and the client advertises
that repository as its MCP root — so the server resolves the request's scope on
the call itself (#345) rather than from its working directory.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.config import reload as reload_config
from tests.conftest import model_available

runner = CliRunner()

if not model_available():
    reason = "Embedding model not cached (requires all-MiniLM-L6-v2)"
    if os.environ.get("INDEXED_REQUIRE_LIVE_MODEL") == "1":
        pytest.fail(reason, pytrace=False)
    pytestmark = pytest.mark.skip(reason=reason)


COLLECTION = "mcp-v2-net"
NEEDLE_QUERY = '"penguin" migration survey along the Antarctic coastline'


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point global storage (``~/.indexed``) at ``tmp_path/home`` (cf. #112)."""
    # Honour an explicit cache setting; only fall back to the default location.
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
    reload_config()
    yield home
    reload_config()


def _define(repo: Path, *names: str) -> Path:
    """Write the workspace definition selecting ``names`` from the global store."""
    entries = ", ".join(f'"{name}"' for name in names)
    path = repo / "indexed.toml"
    path.write_text(
        f"version = 1\n\n[collections]\nuse = [{entries}]\n", encoding="utf-8"
    )
    return path


def _roots_callback(*repos: Path):
    """Advertise ``repos`` as the client's MCP roots (declares the capability)."""
    from mcp.types import ListRootsResult, Root
    from pydantic import FileUrl

    async def callback(_context):
        return ListRootsResult(
            roots=[
                Root(uri=FileUrl(repo.resolve().as_uri()), name=repo.name)
                for repo in repos
            ]
        )

    return callback


def _extract_payload(result) -> dict:
    """Pull the tool's dict result out of an MCP ``CallToolResult``."""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        # FastMCP wraps a bare dict return under a "result" key when it is not a
        # declared object schema; unwrap either shape.
        return structured.get("result", structured)
    content = getattr(result, "content", None) or []
    for block in content:
        text = getattr(block, "text", None)
        if text:
            return json.loads(text)
    raise AssertionError(f"no parseable payload in MCP result: {result!r}")


@asynccontextmanager
async def _mcp_session(repo: Path, *, dense: bool = False) -> AsyncIterator[Any]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {**os.environ, "TQDM_DISABLE": "1"}
    if dense:
        env["INDEXED__CORE__V2__RANKING__MODE"] = "dense"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "indexed.mcp.cli", "run", "--no-banner"],
        cwd=str(repo),
        env=env,
    )
    # Generous read timeout: the FIRST v2 search loads the embedding model in the
    # server subprocess (a few seconds), well within this bound.
    async with stdio_client(params) as (read, write):
        async with ClientSession(
            read,
            write,
            list_roots_callback=_roots_callback(repo),
            read_timeout_seconds=120.0,
        ) as session:
            await session.initialize()
            yield session


async def _drive_mcp_search(repo: Path, *, dense: bool = False) -> dict:
    async with _mcp_session(repo, dense=dense) as session:
        result = await session.call_tool("search", {"query": NEEDLE_QUERY})
    return _extract_payload(result)


async def _drive_mcp_ages(repo: Path) -> list[str]:
    """``refreshed_at`` as ``search``, ``search_collection`` and ``expand`` say it."""
    async with _mcp_session(repo) as session:

        async def call(tool: str, arguments: dict) -> dict:
            return _extract_payload(await session.call_tool(tool, arguments))

        found = await call("search", {"query": NEEDLE_QUERY})
        named = await call(
            "search_collection", {"collection": COLLECTION, "query": NEEDLE_QUERY}
        )
        expanded = await call(
            "expand", {"reference": found["documents"][0]["hits"][0]["ref"]}
        )
    return [
        found["sources"][0]["refreshed_at"],
        named["sources"][0]["refreshed_at"],
        expanded["document"]["refreshed_at"],
    ]


def test_mcp_v2_search_out_of_process(
    tmp_path: Path,
    isolated_home: Path,
    files_corpus: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    for key in ("INDEXED__CORE__ENGINE", "INDEXED__CORE__V2__RANKING__MODE"):
        monkeypatch.delenv(key, raising=False)

    # Create the v2 collection in-process (fast); the subprocess only reads it.
    # No ``--local``: with no local ``.indexed`` here, the global store is used.
    created = runner.invoke(
        app,
        [
            "--log-level",
            "ERROR",
            "create",
            "files",
            "--collection",
            COLLECTION,
            "--path",
            str(files_corpus),
            "--no-cache",
        ],
    )
    assert created.exit_code == 0, created.stdout + created.stderr
    collections_dir = isolated_home / ".indexed" / "data" / "collections"
    manifest = json.loads((collections_dir / COLLECTION / "manifest.json").read_text())
    assert manifest["version"] == "2", "collection must be a v2 collection"

    # The definition selects it from the global store; the client's root is the
    # repository that carries the definition.
    _define(repo, COLLECTION)

    payload = asyncio.run(_drive_mcp_search(repo))

    results = payload.get("documents") or []
    assert results, f"MCP v2 search returned no results: {payload!r}"
    top = results[0]
    assert top["id"].endswith("needle.txt"), (
        f"expected needle.txt as top MCP v2 hit, got {top['id']!r}"
    )
    assert top["collection"] == COLLECTION
    assert top["source_type"] == "localFiles"
    assert "penguin" in top["hits"][0]["text"].lower()
    assert top["score_kind"] == "hybrid"

    dense = asyncio.run(_drive_mcp_search(repo, dense=True))["documents"][0]
    assert dense["score_kind"] == "cosine"
    assert dense["id"] == top["id"]
    assert dense["hits"][0]["score"] != top["hits"][0]["score"]


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="Unix runtime")
def test_shared_search_across_processes(
    tmp_path: Path,
    isolated_home: Path,
    files_corpus: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A local fallback can return correct hits without ever using the worker."""
    from indexed.core.model_cache import _select_cached_snapshot
    from tests.integration.test_lsp_out_of_process import LspSession

    snapshot = _select_cached_snapshot("all-MiniLM-L6-v2")
    if not snapshot or not (snapshot / "onnx/model.onnx").is_file():
        pytest.skip("Shared search requires the ONNX export")
    repo = tmp_path / "workspace"
    repo.mkdir()
    monkeypatch.chdir(repo)
    _define(repo, COLLECTION)

    def cli(*args: str) -> str:
        return subprocess.run(
            [sys.executable, "-m", "indexed.cli.app", *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=90,
        ).stdout

    def status() -> dict:
        return json.loads(cli("runtime", "status", "--json"))

    cli("create", "files", "--path", str(files_corpus), "--collection", COLLECTION)
    direct = asyncio.run(_drive_mcp_search(repo))
    monkeypatch.setenv("INDEXED__RUNTIME__ENABLED", "true")
    try:
        cli("init")
        first = json.loads(cli("search", NEEDLE_QUERY, "--json"))
        assert first["documents"][0]["id"].endswith("needle.txt")
        state = status()
        assert state["ready"] and state["searches"] == 1
        assert asyncio.run(_drive_mcp_search(repo)) == direct
        assert status()["searches"] == 2
        lsp = LspSession(repo, local=False)
        try:
            lsp.request(1, "initialize", {"capabilities": {}})
            lsp.notify("initialized", {})
            answer = lsp.request(2, "workspace/symbol", {"query": NEEDLE_QUERY})
            assert "result" in answer
            lsp.request(3, "shutdown")
            lsp.notify("exit", {})
        finally:
            lsp.close()
        after = status()
        assert after["pid"] == state["pid"] and after["searches"] == 3
        store = isolated_home / ".indexed/data/collections" / COLLECTION
        updated = json.loads((store / "manifest.json").read_text())["updatedTime"]
        assert first["sources"][0]["refreshed_at"] == updated
        assert asyncio.run(_drive_mcp_ages(repo)) == [updated] * 3
        assert status()["searches"] == 5
        old = store.rename(tmp_path / "old")
        assert not asyncio.run(_drive_mcp_search(repo))["documents"]
        (files_corpus / "needle.txt").write_text("Entirely unrelated content.")
        cli("create", "files", "--path", str(files_corpus), "--collection", COLLECTION)
        assert asyncio.run(_drive_mcp_search(repo))["documents"] != direct["documents"]
        store.rename(tmp_path / "replacement")
        old.rename(store)
        assert asyncio.run(_drive_mcp_search(repo)) == direct
        assert status()["pid"] == state["pid"]
        cli("runtime", "stop")
        assert not status()["running"]
        assert asyncio.run(_drive_mcp_search(repo)) == direct
        assert status()["pid"] != state["pid"]
    finally:
        cli("runtime", "stop")
