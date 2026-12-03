"""Indexed MCP Server using FastMCP.

Provides search and inspect capabilities for document collections via MCP tools and resources.
Uses FastMCP server lifespan for configuration initialization.

No response-caching middleware is registered: the process-lifetime searcher
cache in ``SearchService`` already keeps the FAISS index and document mapping
loaded across requests, and a TTL cache here would serve stale results
(including cached error envelopes) for up to an hour after a re-index
(foundation/6 E9).
"""

from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Type, TypedDict

from fastmcp import FastMCP

from indexed.core.facade_config import CoreV1SearchConfig, MCPConfig
from indexed.config import get_config

from indexed.cli.composition import register_app_config
from indexed.cli.composition import CliContext
from indexed.cli.composition import resolve_engine_selector

from .config import resolve_cli_context
from .resources import register_resources
from .tools import register_tools


class LifespanState(TypedDict):
    """Type definition for lifespan state returned to tools/resources."""

    mcp_config: MCPConfig
    search_config: CoreV1SearchConfig
    cli_context: CliContext
    # Default engine for new collections, resolved once at startup (core-v2/1).
    # The read-only MCP tools route per collection through the facade; this is
    # the create-time default (MCP has no create tool today) — stored, minimal.
    engine: str


def _get_config(model_cls: Type[Any]) -> Any:
    """Load configuration for the given model class, falling back to defaults."""
    try:
        provider = get_config().bind()
        return provider.get(model_cls)
    except Exception:
        return model_cls()


@asynccontextmanager
async def lifespan(server: FastMCP) -> AsyncGenerator[LifespanState, None]:
    """Server lifespan context manager for configuration initialization."""
    config_service = get_config()
    register_app_config(config_service)
    # No lifespan context exists yet during startup, so this call always
    # falls through resolve_cli_context's fresh-resolution path (R2),
    # degrading to a default global-mode context rather than letting a
    # malformed/unreadable config.toml crash server startup.
    cli_context = resolve_cli_context(None)
    mcp_config = _get_config(MCPConfig)
    search_config = _get_config(CoreV1SearchConfig)
    try:
        engine = resolve_engine_selector(None, config_service)
    except Exception:
        # Same tolerance as _get_config above: a malformed/unreadable
        # config.toml (or an invalid [core] engine value) must not crash
        # server startup — this field has no consumer yet (issue #186).
        engine = "1"

    # Opt-in freshness (issue #67 slice 2). With the gate off this branch costs
    # one attribute read and imports nothing: the watcher module and the
    # engine/connector imports it needs stay inside the enabled path.
    watchers = None
    if getattr(mcp_config, "watch_enabled", False):
        from indexed.cli.composition import wiring_kwargs_for_update
        from indexed.parsing._model_window import prewarm_tokenizer

        from .watch import start_watchers_if_enabled

        # The catch-up update runs in a worker thread while the first search
        # may first-import `transformers` on this one; the loser of that race
        # used to cache a degraded tokenizer for the whole process (#335).
        # Warm it here, before any watcher thread exists. The deeper LlamaIndex
        # stack gets the same treatment one call down, inside
        # `start_watchers_if_enabled`, which imports it on this thread before it
        # creates a single watcher (#358).
        prewarm_tokenizer()

        update_wiring = wiring_kwargs_for_update(cli_context)
        watchers = await start_watchers_if_enabled(
            mcp_config,
            collections_path=cli_context.collections_path,
            config_service=config_service,
            manifest_factory=update_wiring["manifest_factory"],
        )
    try:
        yield {
            "mcp_config": mcp_config,
            "search_config": search_config,
            "cli_context": cli_context,
            "engine": engine,
        }
    finally:
        if watchers is not None:
            await watchers.stop()


mcp = FastMCP("Indexed MCP Server", lifespan=lifespan)

register_tools(mcp, lambda: _get_config(CoreV1SearchConfig))
register_resources(mcp, lambda: _get_config(MCPConfig))
