"""Clone to answer (#476 slice 2 gate): `init`, then an MCP search, out of process.

Real CLI processes, a real MCP stdio server and the real embedding model, against
an empty global store in an isolated ``HOME``.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import model_available

pytestmark = pytest.mark.skipif(
    not model_available(),
    reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
)

NAME = "clone-gate-docs"
NEEDLE = "penguin migration survey along the Antarctic coastline"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _init(cwd: Path, env: dict[str, str], exit_code: int = 0) -> dict:
    result = subprocess.run(
        [sys.executable, "-m", "indexed.cli.app", "--simple-output", "init"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    return json.loads(result.stdout)


async def _search(repo: Path, env: dict[str, str]) -> dict:
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    transport = StdioTransport(
        command=sys.executable,
        args=["-m", "indexed.mcp.cli", "run", "--no-banner", "--log-level", "ERROR"],
        env={**env, "INDEXED_WORKSPACE": str(repo)},
        cwd=str(repo),
    )
    async with Client(transport) as client:
        result: Any = await client.call_tool("search", {"query": NEEDLE})
    structured = result.structured_content
    return structured.get("result", structured)


def test_init_in_a_fresh_clone_answers(tmp_path: Path, isolated_home: Path) -> None:
    env = {**os.environ, "HOME": str(isolated_home), "TQDM_DISABLE": "1"}
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q")
    (origin / "survey.md").write_text(f"# Survey\n\n{NEEDLE}\n", encoding="utf-8")
    (origin / "indexed.toml").write_text(
        f'version = 2\n\n[sources.{NAME}]\ntype = "files"\npath = "."\n',
        encoding="utf-8",
    )
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "seed")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    manifest = (
        isolated_home / ".indexed" / "data" / "collections" / NAME / "manifest.json"
    )
    assert not manifest.exists()

    first = _init(clone, env)
    assert [s["result"] for s in first["sources"]] == ["built"]

    payload = asyncio.run(_search(clone, env))
    assert [doc["collection"] for doc in payload["documents"]] == [NAME], payload

    second = _init(clone, env)
    assert [s["state"] for s in second["sources"]] == ["ready"]

    # A worktree builds its own version and answers from its own files (#494).
    worktree = tmp_path / "worktree"
    _git(clone, "worktree", "add", "-q", str(worktree))
    (worktree / "survey.md").write_text(
        f"# Survey\n\n{NEEDLE}, counted again on the branch\n", encoding="utf-8"
    )
    third = _init(worktree, env)
    assert [(s["state"], s["result"]) for s in third["sources"]] == [
        ("missing", "built")
    ]
    assert "on the branch" in json.dumps(asyncio.run(_search(worktree, env)))
    assert "on the branch" not in json.dumps(asyncio.run(_search(clone, env)))
