"""Run the installed CLI and MCP search and citation smoke in a private fixture."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

COLLECTION = "release-evidence-spec"
SOURCE = "retention.md"
PASSAGE = "Quartzball retention expires after nineteen minutes."
QUERY = '"Quartzball" retention expiration'


def run(cwd: Path, env: dict[str, str], *args: str | Path) -> str:
    result = subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True, timeout=180
    )
    if result.returncode:
        raise RuntimeError(
            f"{args} exited {result.returncode}\n{result.stdout}\n{result.stderr}"
        )
    return result.stdout


def payload(text: str) -> dict[str, Any]:
    result = json.loads(text)
    if not isinstance(result, dict):
        raise ValueError(f"Expected a JSON object, received {result!r}")
    return result


def matching_hit(result: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    assert result["schema"] == "indexed.search/1", result
    assert result["collections"] == [COLLECTION], result
    assert [
        (source["collection"], source["status"]) for source in result["sources"]
    ] == [(COLLECTION, "ok")], result
    assert not result.get("collection_errors"), result
    for document in result["documents"]:
        if document["id"] != SOURCE:
            continue
        for hit in document["hits"]:
            if PASSAGE in hit["text"] and hit.get("ref"):
                assert hit["locator"]["kind"] == "headings", hit
                assert hit["locator"]["headings"][-1] == "Retention", hit
                return document, hit
    raise AssertionError(
        f"Search did not return a citable retention passage: {result!r}"
    )


def verify_expanded(result: dict[str, Any], hit: dict[str, Any]) -> None:
    assert result["schema"] == "indexed.expand/1", result
    reference = result["reference"]
    assert (reference["collection"], reference["document_id"], reference["chunk"]) == (
        COLLECTION,
        SOURCE,
        hit["chunk"],
    ), result
    assert result["anchor"]["returned"] is True, result
    [anchor] = [chunk for chunk in result["chunks"] if chunk["role"] == "match"]
    assert anchor["chunk"] == hit["chunk"] and anchor["text"] == hit["text"], anchor


async def mcp_search(
    daemon: Path, server_cwd: Path, repo: Path, env: dict[str, str], reference: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    transport = StdioTransport(
        command=str(daemon),
        args=["run", "--workspace", str(repo), "--no-banner", "--log-level", "ERROR"],
        env=env,
        cwd=str(server_cwd),
        keep_alive=False,
    )
    async with Client(transport, timeout=90) as client:

        async def tool(name: str, **arguments: Any) -> dict[str, Any]:
            result = await client.call_tool(name, arguments)
            if result.is_error:
                raise RuntimeError(f"MCP {name} failed: {result!r}")
            structured = result.structured_content
            if isinstance(structured, dict):
                return structured.get("result", structured)
            return payload(result.content[0].text)

        found = await tool("search", query=QUERY)
        named = await tool("search_collection", query=QUERY, collection=COLLECTION)
        expanded = await tool("expand", reference=reference)
    return found, named, expanded


def smoke(cli: Path, daemon: Path, cache: Path, root: Path) -> dict[str, Any]:
    home = root / "home"
    repo = root / "repo"
    server_cwd = root / "server"
    for directory in (home, repo, server_cwd):
        directory.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"),
        "HF_HOME": str(cache),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "INDEXED__RUNTIME__ENABLED": "false",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        "GIT_CONFIG_NOSYSTEM": "1",
        "TQDM_DISABLE": "1",
    }
    spec = repo / "spec"
    spec.mkdir()
    (spec / SOURCE).write_text(f"# Retention\n\n{PASSAGE}\n", encoding="utf-8")
    (repo / "indexed.toml").write_text(
        f'version = 2\n\n[sources.{COLLECTION}]\ntype = "files"\npath = "spec"\n',
        encoding="utf-8",
    )
    run(repo, env, "git", "init", "-q")
    run(repo, env, "git", "add", ".")
    run(
        repo,
        env,
        "git",
        "-c",
        "user.name=Indexed Smoke",
        "-c",
        "user.email=smoke@example.test",
        "commit",
        "-qm",
        "Seed Indexed fixture",
    )
    version = run(repo, env, cli, "--version").strip()
    installed = distribution("indexed-sh")
    spec_module = find_spec("indexed")
    assert spec_module is not None and spec_module.origin is not None
    module = Path(spec_module.origin).resolve()
    assert (
        version == installed.version
        and module.is_file()
        and module.is_relative_to(Path(sys.prefix).resolve())
        and module == Path(str(installed.locate_file("indexed/__init__.py"))).resolve()
    ), (
        version,
        installed.version,
        module,
    )
    install = payload(run(repo, env, cli, "--simple-output", "init"))
    assert [source["result"] for source in install["sources"]] == ["built"], install

    cli_search = payload(run(repo, env, cli, "index", "search", QUERY, "--json"))
    document, hit = matching_hit(cli_search)
    cli_expand = payload(run(repo, env, cli, "index", "expand", hit["ref"], "--json"))
    verify_expanded(cli_expand, hit)
    found, named, expanded = asyncio.run(
        mcp_search(daemon, server_cwd, repo, env, hit["ref"])
    )
    for result in (found, named):
        mcp_document, mcp_hit = matching_hit(result)
        assert (
            mcp_document["id"],
            mcp_hit["ref"],
            mcp_hit["text"],
            mcp_hit["locator"],
        ) == (document["id"], hit["ref"], hit["text"], hit["locator"]), result
    verify_expanded(expanded, hit)
    assert expanded == cli_expand, (expanded, cli_expand)
    return {
        "version": version,
        "module": str(module),
        "python": sys.executable,
        "cli": str(cli),
        "mcp": str(daemon),
        "mcp_scope": "explicit-workspace",
        "fixture_revision": run(repo, env, "git", "rev-parse", "HEAD").strip(),
        "cli_search": cli_search,
        "mcp_search": found,
        "mcp_search_collection": named,
        "cli_expand": cli_expand,
        "mcp_expand": expanded,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--indexed", type=Path)
    parser.add_argument("--indexed-mcp", type=Path)
    parser.add_argument("--hf-home", type=Path)
    parser.add_argument("--hf-hub-cache", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--role", choices=("baseline", "candidate"))
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--compare", nargs=2, type=Path, metavar=("BASELINE", "CANDIDATE")
    )
    parser.add_argument("--timing", action="store_true")
    args = parser.parse_args()
    if args.compare:
        from indexed.eval.evidence_capture import compare_captures

        if not (args.fixture and args.out):
            parser.error("--compare requires --fixture and --out")
        try:
            compare_captures(args.fixture, *args.compare, args.out)
        except (ValueError, OSError, TypeError, KeyError) as error:
            parser.exit(
                2, f"Evidence comparison input could not be verified: {error}\n"
            )
        return
    if not (args.indexed and args.indexed_mcp and args.hf_home):
        parser.error("capture requires --indexed, --indexed-mcp and --hf-home")
    cli = args.indexed.resolve(strict=True)
    daemon = args.indexed_mcp.resolve(strict=True)
    cache = args.hf_home.resolve(strict=True)
    if {cli.parent, daemon.parent} != {Path(sys.executable).absolute().parent}:
        parser.error(
            "Use the Python interpreter in the same install as indexed and indexed-mcp"
        )
    if args.fixture:
        from search_evidence_workflow import capture

        if not (args.role and args.out):
            parser.error("--fixture requires --role and --out")
        capture(args, cli, daemon, cache)
        return
    with tempfile.TemporaryDirectory(prefix="indexed-search-e2e-", dir="/tmp") as work:
        result = smoke(cli, daemon, cache, Path(work))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
