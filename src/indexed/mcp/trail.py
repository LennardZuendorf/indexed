"""The MCP ``trail`` tool body: request scope in, payload or error envelope out."""

from __future__ import annotations

import asyncio
from typing import Any

from .collection_errors import enveloped
from .links import _walked_names
from .scope import require_in_scope, resolve_request_scope


async def run_trail(
    ctx: Any, workspace: str | None, collection: str, target: str
) -> dict[str, Any]:
    """Scope the request like ``expand``, then walk ``target``."""
    from indexed.cli.trail_target import trail_scoped

    async def body() -> dict[str, Any]:
        scope = await resolve_request_scope(ctx, workspace=workspace)
        require_in_scope(scope, collection)
        names = await asyncio.to_thread(_walked_names, scope)
        return await asyncio.to_thread(
            trail_scoped,
            scope.workspace,
            scope.collections_path,
            names,
            collection,
            target,
        )

    return await enveloped("Trail", body())


__all__ = ["run_trail"]
