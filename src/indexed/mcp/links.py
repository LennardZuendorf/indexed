"""The MCP ``links`` tool body: request scope in, payload or error envelope out."""

from __future__ import annotations

import asyncio
from typing import Any

from indexed.core import engine

from .collection_errors import enveloped
from .scope import resolve_request_scope


async def run_links(
    ctx: Any,
    workspace: str | None,
    node: str,
    depth: int,
    relations: list[str] | None,
) -> dict[str, Any]:
    """Scope the request, then read the neighbourhood of ``node``."""

    async def body() -> dict[str, Any]:
        scope = await resolve_request_scope(ctx, workspace=workspace)
        return await asyncio.to_thread(
            engine.query_links,
            node,
            scope.selection.scope,
            str(scope.collections_path),
            scope.selection.path.parent,
            depth=depth,
            relations=relations,
        )

    return await enveloped("Links", body())


__all__ = ["run_links"]
