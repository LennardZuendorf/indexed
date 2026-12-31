"""The MCP ``links`` tool body: request scope in, payload or error envelope out."""

from __future__ import annotations

import asyncio
from typing import Any

from indexed.core import engine
from indexed.protocols.graph import GraphFilters

from .collection_errors import enveloped
from .scope import RequestScope, require_in_scope, resolve_request_scope


def walked_names(scope: RequestScope) -> tuple[str, ...]:
    """The collections a link walk reads, as ``link_scope_names`` does for the CLI."""
    if scope.selection is not None:
        return scope.selection.scope
    return tuple(engine.link_collection_names(scope.collections_path))


async def run_links(
    ctx: Any,
    workspace: str | None,
    node: str | None,
    depth: int | None,
    relations: list[str] | None,
    *,
    collection: str | None = None,
    file: str | None = None,
    overview: bool = False,
    direction: str | None = None,
    filters: GraphFilters | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Scope the request, then read a neighbourhood or overview."""

    async def body() -> dict[str, Any]:
        scope = await resolve_request_scope(ctx, workspace=workspace)
        if collection is not None:
            require_in_scope(scope, collection)
        names = await asyncio.to_thread(walked_names, scope)
        return await asyncio.to_thread(
            engine.query_links,
            node,
            names,
            str(scope.collections_path),
            scope.workspace,
            depth=depth,
            relations=relations,
            collection=collection,
            file=file,
            overview=overview,
            direction=direction,
            filters=filters,
            limit=limit,
        )

    return await enveloped("Links", body())


__all__ = ["run_links"]
