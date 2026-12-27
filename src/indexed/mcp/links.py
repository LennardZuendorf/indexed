"""The MCP ``links`` tool body: request scope in, payload or error envelope out."""

from __future__ import annotations

import asyncio
from typing import Any

from indexed.core import engine

from .collection_errors import enveloped
from .scope import RequestScope, resolve_request_scope


def _walked_names(scope: RequestScope) -> tuple[str, ...]:
    """The collections a link walk reads, as ``link_scope_names`` does for the CLI."""
    if scope.selection is not None:
        return scope.selection.scope
    return tuple(engine.link_collection_names(scope.collections_path))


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
        names = await asyncio.to_thread(_walked_names, scope)
        return await asyncio.to_thread(
            engine.query_links,
            node,
            names,
            str(scope.collections_path),
            scope.workspace,
            depth=depth,
            relations=relations,
        )

    return await enveloped("Links", body())


__all__ = ["run_links"]
