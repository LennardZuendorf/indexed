"""Smoke installed links, trail and LSP against a private indexed checkout."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
from time import monotonic, sleep
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

COLLECTION = "code"
FILE = "sample.py"
SYMBOL = "fixture_quartzball"
TARGET = f"{FILE}:1"


def run(root: Path, *command: str | Path) -> str:
    result = subprocess.run(
        command, cwd=root, capture_output=True, text=True, timeout=360, check=False
    )
    if result.returncode:
        raise RuntimeError(
            f"{command!r} exited {result.returncode}\n{result.stdout}\n{result.stderr}"
        )
    return result.stdout


class WorkerUnavailable(ValueError):
    """The warm CLI fixture could not claim a ready local search worker."""


def warm_cli(cli: Path, receipt: Path) -> dict[str, Any]:
    repo = receipt.with_suffix(".repo")
    repo.mkdir()
    files = repo / "files"
    files.mkdir()
    (files / FILE).write_text(
        f"def {SYMBOL}():\n    return 'quartzball lifecycle'\n", encoding="utf-8"
    )
    search = (
        cli,
        "index",
        "search",
        SYMBOL,
        "--collection",
        COLLECTION,
        "--min-relevance",
        "0",
        "--json",
    )
    status = (cli, "runtime", "status", "--json")
    ready = False
    try:
        run(
            repo,
            cli,
            "--simple-output",
            "index",
            "create",
            "files",
            "--collection",
            COLLECTION,
            "--path",
            files,
            "--engine",
            "v2",
        )
        run(repo, *search)
        deadline = monotonic() + 60
        while monotonic() < deadline:
            before = json.loads(run(repo, *status))
            if before["ready"]:
                ready = True
                break
            sleep(0.1)
        if not ready:
            raise WorkerUnavailable(
                "The installed search worker could not become ready"
            )
        timings = []
        for _ in range(3):
            start = monotonic()
            result = json.loads(run(repo, *search))
            timings.append(
                {"operation": "cli-worker-search", "seconds": monotonic() - start}
            )
            [document] = [row for row in result["documents"] if row["id"] == FILE]
            ref = document["hits"][0]["ref"]
            start = monotonic()
            expanded = json.loads(run(repo, cli, "index", "expand", ref, "--json"))
            timings.append(
                {"operation": "cli-global-expand", "seconds": monotonic() - start}
            )
            assert expanded["anchor"]["returned"], expanded
        after = json.loads(run(repo, *status))
        if after["pid"] != before["pid"] or after["searches"] - before["searches"] != 3:
            raise WorkerUnavailable("Timed searches did not use the same local worker")
    finally:
        stopped = json.loads(run(repo, cli, "--simple-output", "runtime", "stop"))
        if (
            ready
            and not stopped["stopped"]
            and json.loads(run(repo, *status))["running"]
        ):
            raise WorkerUnavailable("The private search worker did not stop")
    return {
        "worker_before": before,
        "worker_after": after,
        "worker_stopped": True,
        "timings": timings,
    }


async def graph_tools(
    daemon: Path, outside: Path, root: Path, node: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    transport = StdioTransport(
        command=str(daemon),
        args=["run", "--workspace", str(root), "--no-banner", "--log-level", "ERROR"],
        cwd=str(outside),
        env=dict(os.environ),
        keep_alive=False,
    )
    async with Client(transport, timeout=45) as client:
        trail = await client.call_tool(
            "trail", {"collection": COLLECTION, "target": TARGET}
        )
        links = await client.call_tool("links", {"node": node})
    found = []
    for result in (trail, links):
        assert not result.is_error, result
        data = result.structured_content or json.loads(result.content[0].text)
        found.append(data.get("result", data))
    return found[0], found[1]


async def lsp(cli: Path, repo: Path, log: Path) -> list[dict[str, Any]]:
    with log.open("wb") as errors:
        server = await asyncio.create_subprocess_exec(
            cli,
            "lsp",
            cwd=repo,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=errors,
        )
        assert server.stdin is not None and server.stdout is not None
        transcript: list[dict[str, Any]] = []

        async def send(
            method: str,
            params: dict[str, Any] | None = None,
            request_id: int | None = None,
        ) -> Any:
            message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                message["params"] = params
            if request_id is not None:
                message["id"] = request_id
            data = json.dumps(message).encode()
            transcript.append({"client": message})
            assert server.stdin is not None and server.stdout is not None
            server.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
            await server.stdin.drain()
            if request_id is None:
                return None
            async with asyncio.timeout(90):
                header = await server.stdout.readuntil(b"\r\n\r\n")
                fields = dict(
                    line.split(b":", 1)
                    for line in header.strip().lower().split(b"\r\n")
                )
                frame = await server.stdout.readexactly(int(fields[b"content-length"]))
            reply = json.loads(frame)
            transcript.append({"server": reply})
            assert reply["id"] == request_id and "error" not in reply, reply
            return reply["result"]

        try:
            initialize = await send(
                "initialize", {"rootUri": repo.as_uri(), "capabilities": {}}, 1
            )
            assert initialize["serverInfo"]["name"] == "indexed", initialize
            assert initialize["capabilities"]["workspaceSymbolProvider"] is True, (
                initialize
            )
            await send("initialized", {})
            symbols = await send("workspace/symbol", {"query": SYMBOL}, 2)
            assert any(
                row["location"]["uri"] == (repo / FILE).as_uri() for row in symbols
            ), symbols
            await send("shutdown", request_id=3)
            await send("exit")
            assert await asyncio.wait_for(server.wait(), 10) == 0
        finally:
            if server.returncode is None:
                server.kill()
                await server.wait()
    return transcript


async def smoke(cli: Path, daemon: Path, receipt: Path) -> dict[str, Any]:
    repo = receipt.with_suffix(".repo")
    repo.mkdir()
    (repo / FILE).write_text(
        f"def {SYMBOL}():\n    return 'quartzball lifecycle'\n", encoding="utf-8"
    )
    (repo / "indexed.toml").write_text(
        f'version = 2\n\n[sources.{COLLECTION}]\ntype = "files"\npath = "."\ninclude = ["*.py"]\n',
        encoding="utf-8",
    )
    run(repo, "git", "init", "-q")
    run(repo, "git", "add", ".")
    run(
        repo,
        "git",
        "-c",
        "user.name=Indexed Smoke",
        "-c",
        "user.email=smoke@example.test",
        "commit",
        "-qm",
        "Pin release workflow history",
    )
    revision = run(repo, "git", "rev-parse", "HEAD").strip()
    init = json.loads(run(repo, cli, "--simple-output", "init"))
    assert [row["result"] for row in init["sources"]] == ["built"], init
    trail = json.loads(run(repo, cli, "index", "trail", COLLECTION, TARGET, "--json"))
    assert trail["schema"] == "indexed.trail/1", trail
    assert trail["start"]["head"] == revision and trail["hops"], trail

    node = f"commit||{revision}"
    html = receipt.with_suffix(".html")
    links = json.loads(run(repo, cli, "index", "links", node, "--html", html, "--json"))
    assert links["schema"] == "indexed.links/1" and links["center"] == node, links
    assert node in html.read_text(encoding="utf-8")
    mcp_trail, mcp_links = await graph_tools(daemon, Path.cwd(), repo, node)
    assert mcp_trail == trail, (mcp_trail, trail)
    assert mcp_links == links, (mcp_links, links)
    protocol = await lsp(cli, repo, receipt.with_suffix(".lsp.log"))
    return {
        "revision": revision,
        "init": init,
        "trail": trail,
        "links": links,
        "graph_html": str(html),
        "lsp": protocol,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indexed", type=Path)
    parser.add_argument("indexed_mcp", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--warm-cli", action="store_true")
    args = parser.parse_args()
    os.environ.update(
        INDEXED__RUNTIME__ENABLED=str(args.warm_cli).lower(),
        INDEXED__DEVELOPER__HISTORY=str(not args.warm_cli).lower(),
        GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
        GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
    )
    if args.warm_cli:

        def interrupt(_signum: int, _frame: object) -> None:
            raise InterruptedError("Warm CLI sample interrupted")

        signal.signal(signal.SIGTERM, interrupt)
    try:
        result = (
            warm_cli(args.indexed, args.receipt)
            if args.warm_cli
            else asyncio.run(smoke(args.indexed, args.indexed_mcp, args.receipt))
        )
    except (WorkerUnavailable, subprocess.TimeoutExpired) as exc:
        parser.exit(2, f"{exc}\n")
    args.receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
