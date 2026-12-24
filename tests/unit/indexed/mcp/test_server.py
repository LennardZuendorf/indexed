"""Tests for the MCP server implementation."""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch, MagicMock

import pytest
from indexed.config.errors import ConfigurationError

# Import the server module to access the underlying functions
import indexed.mcp.server as server_module
import indexed.mcp.tools as tools_module
import indexed.mcp.resources as resources_module
from indexed.mcp.server import (
    mcp,
    _get_config,
    lifespan,
)


def run_async(coro_or_result):
    """Run coroutine synchronously or return result directly if not a coroutine."""
    if asyncio.iscoroutine(coro_or_result):
        return asyncio.run(coro_or_result)
    return coro_or_result


def _get_tool(name: str):
    """Fetch a registered tool by name via FastMCP v3 public API."""
    return asyncio.run(mcp.get_tool(name))


def _get_resource(uri: str):
    """Fetch a static resource by URI via FastMCP v3 public API."""
    return asyncio.run(mcp.get_resource(uri))


def _get_template(uri: str):
    """Fetch a parameterised resource template by URI via FastMCP v3 public API."""
    return asyncio.run(mcp.get_resource_template(uri))


def _list_resource_uris() -> list[str]:
    """Return URIs of static resources registered on the server."""
    resources = asyncio.run(mcp.list_resources())
    return [str(r.uri) for r in resources]


def _list_template_uris() -> list[str]:
    """Return URI templates registered on the server."""
    templates = asyncio.run(mcp.list_resource_templates())
    return [t.uri_template for t in templates]


def _list_tool_names() -> list[str]:
    """Return names of registered tools."""
    tools = asyncio.run(mcp.list_tools())
    return [t.name for t in tools]


def _read_resource(uri: str):
    """Dispatch a resource read through FastMCP's full URI resolution."""
    return asyncio.run(mcp.read_resource(uri))


@pytest.fixture(autouse=True)
def mock_fastmcp_context():
    """Provide a minimal FastMCP Context via contextvar for dependency injection."""
    try:
        from fastmcp.server.context import _current_context, Context

        dummy_server = MagicMock()
        ctx = Context(dummy_server)
        token = _current_context.set(ctx)
        yield ctx
        _current_context.reset(token)
    except Exception:
        yield None


@pytest.fixture(autouse=True)
def disable_mcp_response_cache():
    """Prevent ResponseCachingMiddleware from leaking data between tests."""
    from fastmcp.server.middleware.caching import ResponseCachingMiddleware

    original = list(mcp.middleware)
    mcp.middleware = [
        middleware
        for middleware in original
        if not isinstance(middleware, ResponseCachingMiddleware)
    ]
    yield
    mcp.middleware = original


class TestServerInstance:
    """Tests for the FastMCP server instance."""

    def test_server_has_name(self) -> None:
        assert mcp.name == "Indexed MCP Server"

    def test_server_has_lifespan(self) -> None:
        assert mcp._lifespan is not None

    def test_server_has_middleware(self) -> None:
        assert hasattr(mcp, "middleware")


class TestConfigLoading:
    """Tests for configuration loading functions."""

    def test_get_mcp_config_returns_config(self) -> None:
        from indexed.core.facade_config import MCPConfig

        config = _get_config(MCPConfig)
        assert isinstance(config, MCPConfig)

    def test_get_search_config_returns_config(self) -> None:
        from indexed.core.facade_config import CoreV2SearchConfig

        config = _get_config(CoreV2SearchConfig)
        assert isinstance(config, CoreV2SearchConfig)

    def test_get_mcp_config_fallback_on_error(self) -> None:
        from indexed.core.facade_config import MCPConfig

        with patch.object(server_module, "get_config") as mock_config:
            mock_config.side_effect = Exception("Config error")
            config = _get_config(MCPConfig)
            assert isinstance(config, MCPConfig)

    def test_get_search_config_fallback_on_error(self) -> None:
        from indexed.core.facade_config import CoreV2SearchConfig

        with patch.object(server_module, "get_config") as mock_config:
            mock_config.side_effect = Exception("Config error")
            config = _get_config(CoreV2SearchConfig)
            assert isinstance(config, CoreV2SearchConfig)


class TestSearchToolFunction:
    """Tests for the search tool underlying function."""

    @patch.object(tools_module, "svc_status")
    @patch.object(tools_module, "svc_search")
    @patch.object(server_module, "_get_config")
    def test_search_returns_results(
        self,
        mock_get_config: MagicMock,
        mock_search: MagicMock,
        mock_status: MagicMock,
        scoped: Any,
        mcp_status: Any,
    ) -> None:
        mock_config = MagicMock()
        mock_config.max_docs = 10
        mock_config.max_chunks = 5
        mock_config.score_threshold = 0.7
        mock_config.min_relevance = 0.0
        mock_config.include_full_text = False
        mock_config.include_all_chunks = False
        mock_config.include_matched_chunks = True
        mock_get_config.return_value = mock_config
        mock_status.return_value = [
            mcp_status("collection1"),
            mcp_status("collection2"),
        ]

        mock_search.return_value = {
            "collection1": {
                "results": [
                    {
                        "id": "doc1",
                        "url": "file://doc1.md",
                        "matchedChunks": [
                            {
                                "chunkNumber": 0,
                                "score": 0.5,
                                "content": {
                                    "indexedData": "test content from collection1"
                                },
                            }
                        ],
                    }
                ]
            },
            "collection2": {
                "results": [
                    {
                        "id": "doc2",
                        "url": "file://doc2.md",
                        "matchedChunks": [
                            {
                                "chunkNumber": 0,
                                "score": 0.6,
                                "content": {
                                    "indexedData": "test content from collection2"
                                },
                            }
                        ],
                    }
                ]
            },
        }

        search_tool = _get_tool("search")
        assert search_tool is not None
        ctx = scoped("collection1", "collection2")
        result = run_async(search_tool.fn("test query", ctx=ctx))

        assert result["query"] == "test query"
        assert result["schema"] == "indexed.search/1"
        assert result["counts"] == {"documents": 2, "hits": 2}
        assert result["collections"] == ["collection1", "collection2"]
        assert result["collection_errors"] == []
        assert {d["collection"] for d in result["documents"]} == {
            "collection1",
            "collection2",
        }
        mock_search.assert_called_once()

    @patch.object(tools_module, "svc_status")
    @patch.object(tools_module, "svc_search")
    @patch.object(server_module, "_get_config")
    def test_search_handles_error(
        self,
        mock_get_config: MagicMock,
        mock_search: MagicMock,
        mock_status: MagicMock,
        scoped: Any,
        mcp_status: Any,
    ) -> None:
        mock_config = MagicMock()
        mock_get_config.return_value = mock_config
        mock_status.return_value = [mcp_status("col")]
        mock_search.side_effect = ConfigurationError("Search failed")

        search_tool = _get_tool("search")
        assert search_tool is not None
        result = run_async(search_tool.fn("test query", ctx=scoped("col")))

        assert result == {
            "error": "Search failed",
            "type": "ConfigurationError",
        }


class TestSearchCollectionToolFunction:
    """Tests for the search_collection tool underlying function."""

    @patch.object(tools_module, "svc_search")
    @patch.object(tools_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_search_collection_returns_results(
        self,
        mock_get_config: MagicMock,
        mock_status: MagicMock,
        mock_search: MagicMock,
        scoped: Any,
    ) -> None:
        mock_config = MagicMock()
        mock_config.max_docs = 10
        mock_config.max_chunks = 5
        mock_config.score_threshold = 0.7
        mock_config.min_relevance = 0.0
        mock_config.include_full_text = False
        mock_config.include_all_chunks = False
        mock_config.include_matched_chunks = True
        mock_get_config.return_value = mock_config

        mock_status_item = MagicMock()
        mock_status_item.name = "my_collection"
        mock_status_item.indexers = ["default_indexer"]
        mock_status_item.source_type = "localFiles"
        mock_status.return_value = [mock_status_item]

        mock_search.return_value = {
            "my_collection": {
                "results": [
                    {
                        "id": "doc1",
                        "url": "file://doc1.md",
                        "matchedChunks": [
                            {
                                "chunkNumber": 0,
                                "score": 0.5,
                                "content": {"indexedData": "test content"},
                            }
                        ],
                    }
                ]
            }
        }

        search_collection_tool = _get_tool("search_collection")
        assert search_collection_tool is not None
        ctx = scoped("my_collection")
        result = run_async(
            search_collection_tool.fn("my_collection", "test query", ctx=ctx)
        )

        assert result["query"] == "test query"
        assert result["counts"] == {"documents": 1, "hits": 1}
        assert result["documents"][0]["collection"] == "my_collection"
        mock_search.assert_called_once()

    @patch.object(tools_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_search_collection_not_found(
        self,
        mock_get_config: MagicMock,
        mock_status: MagicMock,
        scoped: Any,
    ) -> None:
        mock_config = MagicMock()
        mock_get_config.return_value = mock_config
        mock_status.return_value = []

        search_collection_tool = _get_tool("search_collection")
        assert search_collection_tool is not None
        with patch(
            "indexed.mcp.collection_errors.svc_collection_exists", return_value=False
        ):
            result = run_async(
                search_collection_tool.fn(
                    "nonexistent", "test query", ctx=scoped("nonexistent")
                )
            )

        assert "error" in result
        assert "not found" in result["error"]

    @patch.object(tools_module, "svc_search")
    @patch.object(tools_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_search_collection_handles_error(
        self,
        mock_get_config: MagicMock,
        mock_status: MagicMock,
        mock_search: MagicMock,
        scoped: Any,
    ) -> None:
        mock_config = MagicMock()
        mock_get_config.return_value = mock_config

        mock_status_item = MagicMock()
        mock_status_item.name = "my_collection"
        mock_status_item.indexers = ["default_indexer"]
        mock_status_item.source_type = None
        mock_status.return_value = [mock_status_item]

        mock_search.side_effect = ConfigurationError("Search failed")

        search_collection_tool = _get_tool("search_collection")
        assert search_collection_tool is not None
        ctx = scoped("my_collection")
        result = run_async(
            search_collection_tool.fn("my_collection", "test query", ctx=ctx)
        )

        assert result == {
            "error": "Search failed",
            "type": "ConfigurationError",
        }


class TestCollectionsListResourceFunction:
    """Tests for the collections_list resource underlying function."""

    @patch.object(resources_module, "svc_status")
    def test_collections_list_returns_names(
        self, mock_status: MagicMock, scoped: Any
    ) -> None:
        mock_status1 = MagicMock()
        mock_status1.name = "collection1"
        mock_status2 = MagicMock()
        mock_status2.name = "collection2"
        mock_status.return_value = [mock_status1, mock_status2]

        resource = _get_resource("resource://collections")
        assert resource is not None
        result = run_async(resource.fn(ctx=scoped("collection1", "collection2")))

        assert result["collections"] == ["collection1", "collection2"]
        assert [source["collection"] for source in result["sources"]] == [
            "collection1",
            "collection2",
        ]

    @patch.object(resources_module, "svc_status")
    def test_collections_list_handles_error(
        self, mock_status: MagicMock, scoped: Any
    ) -> None:
        mock_status.side_effect = ConfigurationError("Status failed")

        resource = _get_resource("resource://collections")
        assert resource is not None
        result = run_async(resource.fn(ctx=scoped("col")))

        assert result == {
            "error": "Status failed",
            "type": "ConfigurationError",
        }


class TestCollectionsStatusListResourceFunction:
    """Tests for the collections_status_list resource underlying function."""

    @patch.object(resources_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_collections_status_list_returns_details(
        self, mock_get_config: MagicMock, mock_status: MagicMock, scoped: Any
    ) -> None:
        mock_config = MagicMock()
        mock_config.include_index_size = True
        mock_get_config.return_value = mock_config

        mock_status_item = MagicMock()
        mock_status_item.name = "collection1"
        mock_status_item.number_of_documents = 100
        mock_status_item.number_of_chunks = 500
        mock_status_item.updated_time = "2024-01-01T00:00:00"
        mock_status_item.last_modified_document_time = "2024-01-01T00:00:00"
        mock_status_item.indexers = ["indexer1"]
        mock_status_item.index_size = 1024
        mock_status_item.source_type = "files"
        mock_status_item.relative_path = "./docs"
        mock_status_item.disk_size_bytes = 2048
        mock_status_item.freshness = {
            "status": "stale",
            "summary": "stale — 2 files changed since commit abc1234",
        }
        mock_status.return_value = [mock_status_item]

        resource = _get_resource("resource://collections/status")
        assert resource is not None
        result = run_async(resource.fn(ctx=scoped("collection1")))

        collections = result["collections"]
        assert len(collections) == 1
        assert collections[0]["name"] == "collection1"
        assert collections[0]["number_of_documents"] == 100
        assert collections[0]["number_of_chunks"] == 500
        # #146 slice 1: the status resource asks for freshness and carries it.
        assert mock_status.call_args.kwargs["include_freshness"] is True
        assert collections[0]["freshness"]["status"] == "stale"

    @patch.object(resources_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_collections_status_list_handles_error(
        self, mock_get_config: MagicMock, mock_status: MagicMock, scoped: Any
    ) -> None:
        mock_config = MagicMock()
        mock_get_config.return_value = mock_config
        mock_status.side_effect = ConfigurationError("Status failed")

        resource = _get_resource("resource://collections/status")
        assert resource is not None
        result = run_async(resource.fn(ctx=scoped("col")))

        assert result == {
            "error": "Status failed",
            "type": "ConfigurationError",
        }


class TestCollectionStatusResourceTemplateFunction:
    """Tests for the collection_status resource template underlying function."""

    @patch.object(resources_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_collection_status_returns_details(
        self,
        mock_get_config: MagicMock,
        mock_status: MagicMock,
        scoped: Any,
        bound: Any,
    ) -> None:
        mock_config = MagicMock()
        mock_config.include_index_size = True
        mock_get_config.return_value = mock_config

        mock_status_item = MagicMock()
        mock_status_item.name = "my_collection"
        mock_status_item.number_of_documents = 50
        mock_status_item.number_of_chunks = 250
        mock_status_item.updated_time = "2024-01-01T00:00:00"
        mock_status_item.last_modified_document_time = "2024-01-01T00:00:00"
        mock_status_item.indexers = ["indexer1"]
        mock_status_item.index_size = 512
        mock_status_item.source_type = "jira"
        mock_status_item.relative_path = None
        mock_status_item.disk_size_bytes = 1024
        mock_status.return_value = [mock_status_item]

        template = _get_template("resource://collection/{name}")
        assert template is not None
        with bound(scoped("my_collection")):
            result = run_async(template.fn(name="my_collection"))

        assert result["name"] == "my_collection"
        assert result["number_of_documents"] == 50

    @patch.object(resources_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_collection_status_not_found(
        self,
        mock_get_config: MagicMock,
        mock_status: MagicMock,
        scoped: Any,
        bound: Any,
    ) -> None:
        mock_config = MagicMock()
        mock_get_config.return_value = mock_config
        mock_status.return_value = []

        template = _get_template("resource://collection/{name}")
        assert template is not None
        with (
            patch(
                "indexed.mcp.collection_errors.svc_collection_exists",
                return_value=False,
            ),
            bound(scoped("nonexistent")),
        ):
            result = run_async(template.fn(name="nonexistent"))

        assert "error" in result
        assert "not found" in result["error"]

    @patch.object(resources_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_collection_status_handles_error(
        self,
        mock_get_config: MagicMock,
        mock_status: MagicMock,
        scoped: Any,
        bound: Any,
    ) -> None:
        mock_config = MagicMock()
        mock_get_config.return_value = mock_config
        mock_status.side_effect = ConfigurationError("Status failed")

        template = _get_template("resource://collection/{name}")
        assert template is not None
        with bound(scoped("my_collection")):
            result = run_async(template.fn(name="my_collection"))

        assert result == {
            "error": "Status failed",
            "type": "ConfigurationError",
        }


class TestToolRegistration:
    """Tests to verify tools are properly registered with FastMCP."""

    def test_search_tool_registered(self) -> None:
        assert "search" in _list_tool_names()

    def test_search_collection_tool_registered(self) -> None:
        assert "search_collection" in _list_tool_names()

    def test_search_tool_has_description(self) -> None:
        tool = _get_tool("search")
        assert tool is not None
        assert tool.description is not None
        # The description is the tool's only documentation for an agent: it must
        # open by naming what the tool does, say what decides the result set
        # (the scope contract, not a phrase that drifts with the wording), and
        # leave its required argument documented in the schema.
        description = tool.description.strip()
        assert description.startswith("Search ")
        assert "collection" in description.lower()
        assert tool.parameters["properties"]["query"]["description"]

    def test_search_collection_tool_has_description(self) -> None:
        tool = _get_tool("search_collection")
        assert tool is not None
        assert tool.description is not None
        assert "specific" in tool.description.lower()


class TestResourceRegistration:
    """Tests to verify resources are properly registered with FastMCP."""

    def test_collections_list_resource_registered(self) -> None:
        assert "resource://collections" in _list_resource_uris()

    def test_collections_status_resource_registered(self) -> None:
        assert "resource://collections/status" in _list_resource_uris()

    def test_collection_status_template_registered(self) -> None:
        assert "resource://collection/{name}" in _list_template_uris()

    def test_collections_list_resource_has_name(self) -> None:
        resource = _get_resource("resource://collections")
        assert resource is not None
        assert resource.name == "CollectionsList"

    def test_collections_status_resource_has_name(self) -> None:
        resource = _get_resource("resource://collections/status")
        assert resource is not None
        assert resource.name == "CollectionsStatusList"


class TestResourceDispatch:
    """End-to-end resource dispatch tests via mcp.read_resource()."""

    @patch.object(resources_module, "svc_status")
    def test_read_collections_static(self, mock_status: MagicMock, scoped: Any) -> None:
        item = MagicMock()
        item.name = "alpha"
        mock_status.return_value = [item]
        # A read through FastMCP builds its own Context; ``scoped`` gives that
        # context the client roots a real MCP client advertises (#345).
        scoped("alpha")

        result = _read_resource("resource://collections")

        assert result.contents
        assert "alpha" in result.contents[0].content

    @patch.object(resources_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_read_collections_status_static(
        self, mock_get_config: MagicMock, mock_status: MagicMock, scoped: Any
    ) -> None:
        from indexed.core.facade_config import MCPConfig

        mock_get_config.return_value = MCPConfig()
        item = MagicMock()
        item.name = "alpha"
        item.number_of_documents = 1
        item.number_of_chunks = 2
        item.updated_time = None
        item.last_modified_document_time = None
        item.indexers = []
        item.index_size = 0
        item.source_type = "files"
        item.relative_path = None
        item.disk_size_bytes = 0
        mock_status.return_value = [item]
        scoped("alpha")

        result = _read_resource("resource://collections/status")

        assert result.contents
        assert "alpha" in result.contents[0].content

    @patch.object(resources_module, "svc_status")
    @patch.object(server_module, "_get_config")
    def test_read_single_collection_template(
        self, mock_get_config: MagicMock, mock_status: MagicMock, scoped: Any
    ) -> None:
        from indexed.core.facade_config import MCPConfig

        mock_get_config.return_value = MCPConfig()
        item = MagicMock()
        item.name = "beta"
        item.number_of_documents = 3
        item.number_of_chunks = 9
        item.updated_time = None
        item.last_modified_document_time = None
        item.indexers = []
        item.index_size = 0
        item.source_type = "files"
        item.relative_path = None
        item.disk_size_bytes = 0
        mock_status.return_value = [item]
        scoped("beta")

        result = _read_resource("resource://collection/beta")

        assert result.contents
        assert "beta" in result.contents[0].content
        assert "number_of_documents" in result.contents[0].content

    @patch("indexed.mcp.collection_errors.svc_collection_exists")
    @patch.object(resources_module, "svc_status", return_value=[])
    @patch.object(server_module, "_get_config")
    def test_unreadable_collection_resource_is_not_called_missing(
        self,
        mock_get_config: MagicMock,
        _mock_status: MagicMock,
        mock_exists: MagicMock,
        scoped: Any,
    ) -> None:
        """#112: the single-collection resource must not blame the caller's spelling."""
        from indexed.core.facade_config import MCPConfig

        mock_get_config.return_value = MCPConfig()
        # Both names are in the request's scope, so the answer turns on the
        # store, not on the scope refusing them.
        scoped("broken", "ghost")

        mock_exists.return_value = True
        result = _read_resource("resource://collection/broken")
        assert "has no usable index" in str(result.contents[0].content)

        mock_exists.return_value = False
        result = _read_resource("resource://collection/ghost")
        assert "not found" in str(result.contents[0].content)


class TestLifespan:
    """Tests for server lifespan context manager."""

    @patch.object(server_module, "_get_config")
    def test_lifespan_yields_config(self, mock_get_config: MagicMock) -> None:
        from indexed.core.facade_config import MCPConfig, CoreV2SearchConfig

        mock_mcp_config = MCPConfig()
        mock_search_config = CoreV2SearchConfig()

        def _side_effect(model_cls: type) -> object:
            if model_cls is MCPConfig:
                return mock_mcp_config
            return mock_search_config

        mock_get_config.side_effect = _side_effect

        async def run_lifespan():
            async with lifespan(mcp) as state:
                return state

        result = run_async(run_lifespan())

        assert "mcp_config" in result
        assert "search_config" in result
        assert result["mcp_config"] == mock_mcp_config
        assert result["search_config"] == mock_search_config

    def test_lifespan_yields_despite_malformed_global_config(
        self, tmp_path, monkeypatch
    ) -> None:
        """R2: a malformed global config.toml must not crash the lifespan —
        ``resolve_collections_context()`` should degrade to a default
        global-mode context instead of letting TOMLDecodeError escape."""
        from indexed.config import reload as reload_config

        fake_home = tmp_path / "home"
        global_root = fake_home / ".indexed"
        global_root.mkdir(parents=True)
        (global_root / "config.toml").write_text("not [ valid toml")

        monkeypatch.setattr(Path, "home", lambda: fake_home)
        reload_config()

        async def run_lifespan():
            async with lifespan(mcp) as state:
                return state

        result = run_async(run_lifespan())

        assert "cli_context" in result
        assert result["cli_context"].mode == "global"

    def test_lifespan_survives_bad_core_engine_value(
        self, tmp_path, monkeypatch
    ) -> None:
        """issue #186: an unguarded resolve_engine_selector(None, ...) call in
        lifespan() crashes MCP startup on a syntactically-valid config.toml
        whose [core] engine value is invalid — unlike every sibling config
        read in lifespan(), which is wrapped via _get_config for exactly this
        reason. A bad value must degrade the same way, not crash the server."""
        from indexed.config import reload as reload_config

        fake_home = tmp_path / "home"
        global_root = fake_home / ".indexed"
        global_root.mkdir(parents=True)
        (global_root / "config.toml").write_text('[core]\nengine = "v9"\n')

        monkeypatch.setattr(Path, "home", lambda: fake_home)
        reload_config()

        async def run_lifespan():
            async with lifespan(mcp) as state:
                return state

        result = run_async(run_lifespan())

        assert result["engine"] == "2"


class TestContextHandling:
    """Tests for context handling in tools and resources."""

    @patch.object(tools_module, "svc_status")
    @patch.object(tools_module, "svc_search")
    @patch.object(tools_module, "_resolve_config")
    def test_search_scopes_by_the_requests_roots_not_the_lifespan_store(
        self,
        mock_resolve_config: MagicMock,
        mock_search: MagicMock,
        mock_status: MagicMock,
        scoped: Any,
        mcp_status: Any,
        home: Path,
    ) -> None:
        """#345: scope belongs to the request, not to the server's lifespan.

        One server serves many clients; a ``cli_context`` captured at startup
        (another workspace's store) must not decide which collections a client
        searches — the client's roots, and the ``indexed.toml`` they resolve to,
        do.
        """
        decoy_store = home.parent / "decoy-store"
        mock_resolve_config.return_value = MagicMock()
        mock_status.return_value = [mcp_status("alpha-docs")]
        mock_search.return_value = {}

        decoy = MagicMock(collections_path=decoy_store)
        ctx = scoped("alpha-docs", lifespan={"cli_context": decoy})
        run_async(_get_tool("search").fn("test query", ctx=ctx))

        mock_search.assert_called_once()
        kwargs = mock_search.call_args.kwargs
        assert [config.name for config in kwargs["configs"]] == ["alpha-docs"]
        expected_store = home / ".indexed" / "data" / "collections"
        assert kwargs["collections_path"] == str(expected_store)
        assert kwargs["shared"] is True
        assert kwargs["collections_path"] != str(decoy_store)

    @patch.object(tools_module, "svc_status")
    @patch.object(tools_module, "svc_search")
    @patch.object(server_module, "_get_config")
    def test_search_works_when_the_context_has_no_lifespan_state(
        self,
        mock_get_config: MagicMock,
        mock_search: MagicMock,
        mock_status: MagicMock,
        scoped: Any,
        mcp_status: Any,
    ) -> None:
        """#345: a request whose roots resolve needs no lifespan state at all.

        The scope comes from the roots and the configuration from the server's
        own getter, so a client that never inherited a startup context is served
        exactly like any other.
        """
        from indexed.core.facade_config import CoreV2SearchConfig

        mock_get_config.return_value = CoreV2SearchConfig()
        mock_status.return_value = [mcp_status("alpha-docs")]
        mock_search.return_value = {}

        ctx = scoped("alpha-docs")
        assert ctx.lifespan_context == {}
        run_async(_get_tool("search").fn("test query", ctx=ctx))

        mock_search.assert_called_once()
        mock_get_config.assert_called()
        configs = mock_search.call_args.kwargs["configs"]
        assert [config.name for config in configs] == ["alpha-docs"]

    def test_resolve_config_returns_lifespan_value(self) -> None:
        """Direct test: resolve_config returns the lifespan-stored config when present."""
        from indexed.mcp.config import resolve_config
        from indexed.core.facade_config import MCPConfig

        cfg = MCPConfig()
        ctx = MagicMock()
        ctx.lifespan_context = {"mcp_config": cfg}
        loader = MagicMock()

        result = resolve_config(ctx, "mcp_config", loader)

        assert result is cfg
        loader.assert_not_called()

    def test_resolve_config_falls_back_to_loader_when_key_missing(self) -> None:
        """Direct test: resolve_config calls loader when ctx has no matching key."""
        from indexed.mcp.config import resolve_config
        from indexed.core.facade_config import MCPConfig

        cfg = MCPConfig()
        ctx = MagicMock()
        ctx.lifespan_context = {}
        loader = MagicMock(return_value=cfg)

        result = resolve_config(ctx, "mcp_config", loader)

        assert result is cfg
        loader.assert_called_once()

    def test_resolve_config_falls_back_to_loader_when_ctx_none(self) -> None:
        """Direct test: resolve_config calls loader when ctx is None."""
        from indexed.mcp.config import resolve_config
        from indexed.core.facade_config import MCPConfig

        cfg = MCPConfig()
        loader = MagicMock(return_value=cfg)

        result = resolve_config(None, "mcp_config", loader)

        assert result is cfg
        loader.assert_called_once()
