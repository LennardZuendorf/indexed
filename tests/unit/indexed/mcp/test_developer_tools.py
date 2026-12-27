import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastmcp.tools.function_tool import FunctionTool

from indexed.mcp.server import mcp
from indexed.mcp import tools


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("navigate", ["a.py", 0, 1, "definition"]),
        ("open_history", ["handle"]),
        ("search_history", ["query"]),
    ],
)
def test_reject_foreign_collection(monkeypatch, tmp_path, name, args):
    scope = SimpleNamespace(
        selection=SimpleNamespace(scope=(), path=tmp_path),
        collections_path=tmp_path,
        workspace=tmp_path,
    )
    monkeypatch.setattr(tools, "resolve_request_scope", AsyncMock(return_value=scope))
    tool = asyncio.run(mcp.get_tool(name))
    assert isinstance(tool, FunctionTool)
    result = asyncio.run(tool.fn("other", *args))
    assert result["type"] == "CollectionOutsideScopeError"


def test_reject_untrusted_provider(monkeypatch, tmp_path):
    from indexed.cli.knowledge.commands.navigate import navigate_scoped

    monkeypatch.delenv("INDEXED__DEVELOPER__PYTHON_SERVER", raising=False)
    with pytest.raises(ValueError, match="absolute"):
        navigate_scoped(tmp_path, tmp_path, "code", "a.py", 0, 1, "definition", 1, 50)


def test_disabled_and_legacy_history(monkeypatch, tmp_path):
    import indexed.config.developer as config

    scope = SimpleNamespace(
        selection=SimpleNamespace(scope=("code",), path=tmp_path / "indexed.toml"),
        workspace=tmp_path,
        collections_path=tmp_path,
    )
    monkeypatch.setattr(tools, "resolve_request_scope", AsyncMock(return_value=scope))
    tool = asyncio.run(mcp.get_tool("search_history"))
    assert isinstance(tool, FunctionTool)
    for enabled, expected in [
        (False, "Enable developer.history"),
        (True, "managed checkout"),
    ]:
        monkeypatch.setattr(
            config, "get_developer_config", lambda: SimpleNamespace(history=enabled)
        )
        result = asyncio.run(tool.fn("code", "query"))
        assert expected in result["error"]


def test_history_lease(monkeypatch, tmp_path):
    from contextlib import nullcontext
    import indexed.config.developer as config
    import indexed.config.checkout_generations as generations
    from indexed.core import engine

    scope = SimpleNamespace(
        selection=SimpleNamespace(scope=("code",), path=tmp_path / "indexed.toml"),
        workspace=tmp_path,
        collections_path=tmp_path,
    )
    monkeypatch.setattr(tools, "resolve_request_scope", AsyncMock(return_value=scope))
    monkeypatch.setattr(
        config, "get_developer_config", lambda: SimpleNamespace(history=True)
    )

    def lease(workspace, collection):
        assert workspace == tmp_path and collection == tmp_path / "code"
        return nullcontext((tmp_path / "generation", "ctx"))

    monkeypatch.setattr(generations, "lease_checkout", lease)
    for name, args in [("search_history", ("query", 2)), ("open_history", ("handle",))]:
        monkeypatch.setattr(engine, name, lambda *values: {"args": values})
        tool = asyncio.run(mcp.get_tool(name))
        assert isinstance(tool, FunctionTool)
        result = asyncio.run(tool.fn("code", *args))
        assert result["args"] == ("ctx", tmp_path / "generation", *args)

    monkeypatch.setattr(
        config,
        "get_developer_config",
        lambda: SimpleNamespace(history=True, semantic_history=True),
    )
    monkeypatch.setattr(
        engine, "search_history", lambda *values, semantic: {"semantic": semantic}
    )
    tool = asyncio.run(mcp.get_tool("search_history"))
    assert isinstance(tool, FunctionTool)
    assert tool and "semantic" in tool.parameters["properties"]
    assert asyncio.run(tool.fn("code", "query", semantic=True)) == {"semantic": True}
