"""The CLI, offline page and default MCP transport read one scoped graph."""

import asyncio
import json
import re
from unittest.mock import patch

import pytest
from fastmcp import Client
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.mcp.server import mcp


def _cli(*args):
    result = CliRunner().invoke(app, ["--simple-output", *args])
    assert result.exit_code == 0, result.output
    return result.stdout


@pytest.fixture
def project(isolated_home, tmp_path, monkeypatch):
    from llama_index.core.embeddings import MockEmbedding

    root = tmp_path / "project"
    src = root / "src"
    src.mkdir(parents=True)
    (src / "orders.py").write_text("total = 1\n")
    (src / "api.py").write_text("import src.orders\n")
    (root / "App.cs").write_text("using System.IO;\n")
    (root / "app.ts").write_text('import "react";\n')
    (src / "generated.py").write_text("import src.orders\n")
    monkeypatch.chdir(root)
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    with patch(
        "indexed.core.v2.embedding.local.build_embed_model",
        return_value=MockEmbedding(embed_dim=8),
    ):
        _cli(
            "index",
            "create",
            "files",
            "--path",
            ".",
            "--collection",
            "app",
            "--no-cache",
        )
    (root / "indexed.toml").write_text('version = 1\n[collections]\nuse = ["app"]\n')
    return root


def test_graph_navigation(project):
    options = [
        "--kind",
        "file",
        "--collection-name",
        "app",
        "--source-type",
        "files",
        "--group",
        "Root",
        "--group",
        "src",
        "--include",
        "src",
        "--exclude",
        "src/generated.py",
        "--path-regex",
        r"\.py$",
        "--hide-unused",
        "--relation",
        "imports",
        "--limit",
        "2",
    ]
    filters = dict(
        kinds=["file"],
        collections=["app"],
        source_types=["files"],
        groups=["Root", "src"],
        include=["src"],
        exclude=["src/generated.py"],
        path_regex=r"\.py$",
        hide_unused=True,
    )
    overview = json.loads(_cli("graph", "export", "--json", *options))
    assert overview["schema"] == "indexed.overview/1"
    assert len(overview["nodes"]) == 2
    (edge,) = overview["edges"]
    assert edge["relation"] == "imports" and edge["proofs"]
    _cli("graph", "open", "--no-open", "--html", "view.html", *options)
    page = (project / "view.html").read_text()
    embedded = re.search(
        r'<script id="data" type="application/json">(.*?)</script>', page, re.S
    )
    assert embedded
    data = json.loads(embedded[1])
    for link in data["edges"]:
        assert link.pop("label") == "imports"
    assert data == overview
    walk = json.loads(
        _cli(
            "index",
            "links",
            "--json",
            "--collection",
            "app",
            "--file",
            "src/orders.py",
            "--direction",
            "in",
            *options,
        )
    )
    assert walk["center"] == edge["to"] and walk["edges"] == [edge]

    async def check():
        async with Client(mcp, roots=[project.as_uri()]) as client:
            args = dict(filters=filters, relations=["imports"], limit=2)
            result = await client.call_tool("links", dict(overview=True, **args))
            assert result.data == overview
            result = await client.call_tool(
                "links", dict(node=edge["to"], direction="in", **args)
            )
            assert result.data == walk
            result = await client.call_tool(
                "links",
                dict(collection="app", file="src/orders.py", direction="in", **args),
            )
            assert result.data == walk
            for module, title in (
                ("module|js|react", "react"),
                ("module|csharp|System.IO", "System.IO"),
            ):
                incoming = await client.call_tool(
                    "links", dict(node=module, direction="in", relations=["imports"])
                )
                assert incoming.data == json.loads(
                    _cli(
                        "index",
                        "links",
                        module,
                        "--direction",
                        "in",
                        "--relation",
                        "imports",
                        "--json",
                    )
                )
                assert incoming.data["edges"][0]["to"] == module
                assert incoming.data["nodes"][module]["title"] == title
            for invalid in (
                {},
                {"collection": "app"},
                {"file": "src/orders.py"},
                dict(node=edge["to"], collection="app", file="src/orders.py"),
                dict(collection="outside", file="src/orders.py"),
                dict(overview=True, depth=1),
                dict(overview=True, direction="both"),
                dict(overview=True, node=edge["to"]),
                dict(overview=True, limit=3001),
            ):
                assert "error" in (await client.call_tool("links", invalid)).data

    asyncio.run(check())


def test_unscoped_discovery_defaults_to_100_nodes(isolated_home, tmp_path, monkeypatch):
    from tests.unit.indexed.core.trail_fixtures import World, issue

    world = World(tmp_path, monkeypatch)
    world.store = isolated_home / ".indexed/data/collections"
    world.store.mkdir(parents=True)
    world.collection("docs", [issue(i) for i in range(1, 102)])
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    monkeypatch.chdir(world.repo)
    full = json.loads(_cli("graph", "export", "--json"))
    assert len(full["nodes"]) == 101 and not full["truncated"]

    async def discover():
        async with Client(mcp) as client:
            return (await client.call_tool("links", {"overview": True})).data

    bounded = asyncio.run(discover())
    assert len(bounded["nodes"]) == 100 and bounded["truncated"]
    assert bounded == json.loads(_cli("graph", "export", "--json", "--limit", "100"))


def test_mcp_rejects_unknown_graph_filters(isolated_home, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    async def check():
        async with Client(mcp) as client:
            for field, value in (("collection", ["app"]), ("pathRegex", "src")):
                result = await client.call_tool(
                    "links",
                    {"overview": True, "filters": {field: value}},
                    raise_on_error=False,
                )
                assert result.is_error
                assert field in str(result.content)

    asyncio.run(check())


def test_overlapping_collections(isolated_home, tmp_path, monkeypatch):
    from tests.unit.indexed.core.trail_fixtures import World, issue, pull

    world = World(tmp_path, monkeypatch)
    world.store = isolated_home / ".indexed/data/collections"
    world.store.mkdir(parents=True)
    world.collection("public", [issue(1), issue(2), pull(3, capped=("files",))])
    world.collection("other", [issue(1, body="other-only note #2"), issue(2)])
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    monkeypatch.chdir(world.repo)
    assert "other-only note" in _cli("graph", "export", "--json")
    options = ["--collection-name", "public"]
    data = json.loads(_cli("graph", "export", "--json", *options))
    assert not data["edges"] and not data["truncated"]
    assert any(
        g["code"] == "truncated" and "files" in g["detail"] for g in data["gaps"]
    )
    _cli("graph", "open", "--no-open", "--html", "public.html", *options)
    page = (world.repo / "public.html").read_text()
    assert "other-only note" not in page
    assert all(set(n["collections"]) == {"public"} for n in data["nodes"].values())

    async def check():
        async with Client(mcp) as client:
            args = {"overview": True, "filters": {"collections": ["public"]}}
            assert (await client.call_tool("links", args)).data == data

    asyncio.run(check())
