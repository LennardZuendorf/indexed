"""Indexed MCP Server using FastMCP.

Provides search and inspect capabilities for document collections via MCP tools and resources.
Uses FastMCP server lifespan for configuration initialization.

Response caching would hide collection updates and stale error envelopes.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Type, TypedDict

from fastmcp import FastMCP
from fastmcp.resources.base import InputRequiredResourceResult
from fastmcp.server.middleware import Middleware
from fastmcp.tools.base import InputRequiredToolResult

from indexed.core.facade_config import (
    CoreV2SearchConfig,
    MCPConfig,
    resolve_refresh_interval,
    resolve_search_config,
)
from indexed.config import get_config

from indexed.cli.composition import register_app_config
from indexed.cli.composition import CliContext
from indexed.cli.composition import resolve_engine_selector

from .config import resolve_cli_context
from .resources import register_resources
from .scope import roots_question
from .tools import register_tools


class LifespanState(TypedDict):
    """Type definition for lifespan state returned to tools/resources."""

    mcp_config: MCPConfig
    search_config: CoreV2SearchConfig
    cli_context: CliContext
    # Effective engine reported by lifespan metadata.
    engine: str
    watchers: Any
    #: The refresh scheduler, or ``None`` when refreshing is off.
    refresher: Any


def _get_config(model_cls: Type[Any]) -> Any:
    """Load configuration for the given model class, falling back to defaults."""
    try:
        if model_cls is CoreV2SearchConfig:
            return resolve_search_config()
        provider = get_config().bind()
        return provider.get(model_cls)
    except Exception:
        return model_cls()


@asynccontextmanager
async def lifespan(server: FastMCP) -> AsyncGenerator[LifespanState, None]:
    """Server lifespan context manager for configuration initialization."""
    from indexed.config import get_collections_path, get_global_root
    from indexed.core.engine import start_runtime

    config_service = get_config()
    register_app_config(config_service)
    # No lifespan context exists yet during startup, so this call always
    # falls through resolve_cli_context's fresh-resolution path (R2),
    # degrading to a default global-mode context rather than letting a
    # malformed/unreadable config.toml crash server startup.
    cli_context = resolve_cli_context(None)
    mcp_config = _get_config(MCPConfig)
    search_config = _get_config(CoreV2SearchConfig)
    try:
        engine = resolve_engine_selector(None, config_service)
    except Exception:
        # Same tolerance as _get_config above: a malformed/unreadable
        # config.toml (or an invalid [core] engine value) must not crash
        # server startup — this field has no consumer yet (issue #186).
        engine = "2"

    # MCP request definitions always select from the global store.
    start_runtime(str(get_collections_path(get_global_root())))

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
        # `start_watchers_if_enabled`, which waits for the import before it
        # creates a single watcher (#358).
        await asyncio.to_thread(prewarm_tokenizer)

        update_wiring = wiring_kwargs_for_update(cli_context)
        watchers = await start_watchers_if_enabled(
            mcp_config,
            collections_path=cli_context.collections_path,
            config_service=config_service,
            manifest_factory=update_wiring["manifest_factory"],
        )
    # Opt-in refresh of remote collections (issue #481). Off imports nothing.
    refresher = None
    refresh_interval = resolve_refresh_interval()
    if refresh_interval is not None:
        from .refresh import start_refresh

        refresher = start_refresh(refresh_interval)
    try:
        yield {
            "mcp_config": mcp_config,
            "search_config": search_config,
            "cli_context": cli_context,
            "engine": engine,
            "watchers": watchers,
            "refresher": refresher,
        }
    finally:
        if refresher is not None:
            await refresher.stop()
        if watchers is not None:
            await watchers.stop()


class _SessionWatch(Middleware):
    async def on_initialize(self, context: Any, call_next: Any) -> Any:
        result = await call_next(context)
        ctx = context.fastmcp_context
        if ctx is not None:
            watchers = ctx.lifespan_context.get("watchers")
            if watchers is not None:
                watchers.managed.connect(ctx)
        return result


class _AskForRoots(Middleware):
    """Asks a modern client for its roots before a tool or resource runs."""

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        if question := roots_question(context.fastmcp_context):
            return InputRequiredToolResult(question)
        return await call_next(context)

    async def on_read_resource(self, context: Any, call_next: Any) -> Any:
        if question := roots_question(context.fastmcp_context):
            return InputRequiredResourceResult(question)
        return await call_next(context)


mcp = FastMCP("Indexed MCP Server", lifespan=lifespan)
mcp.add_middleware(_SessionWatch())
mcp.add_middleware(_AskForRoots())

register_tools(mcp, lambda: _get_config(CoreV2SearchConfig))
register_resources(mcp, lambda: _get_config(MCPConfig))
