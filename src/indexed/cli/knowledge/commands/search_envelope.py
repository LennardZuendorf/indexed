"""``--output json`` extras, added late so the MCP payload and its ceiling stay."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ... import output
from .search_terms import matched_terms, query_terms


def effective_limits(
    max_docs: int,
    max_chunks: int,
    min_relevance: float | None,
    rerank: bool | None,
) -> dict[str, Any] | None:
    """The limits this search ran with; ``None`` outside the envelope."""
    if not output.active():
        return None
    if rerank is None:
        from indexed.core.facade_config import resolve_rerank_config

        rerank = resolve_rerank_config().enabled
    return {
        "max_docs": max_docs,
        "max_chunks": max_chunks,
        "min_relevance": min_relevance,
        "rerank": rerank,
    }


def _status_row(name: str, collections_path: str, workspace: Path | None) -> Any | None:
    """The status of the version the search read, else of the logical collection."""
    from indexed.config.checkout_generations import lease_checkout
    from indexed.config.errors import ConfigurationError
    from indexed.core.engine import status
    from indexed.core.errors import CoreError

    def rows(base: Path) -> list:
        return status([name], collections_path=str(base), include_freshness=True)

    try:
        # The same lease as the search, so another repository's version counts too.
        with lease_checkout(
            workspace, Path(collections_path) / name, read_foreign=True
        ) as (directory, _):
            if found := rows(directory.parent):
                return found[0]
    except ConfigurationError, CoreError, OSError, ValueError:
        pass
    try:
        found = rows(Path(collections_path))
    except CoreError, OSError, ValueError:
        return None
    return found[0] if found else None


def _collection_details(
    names: list[str], collections_path: str, workspace: Path | None
) -> dict[str, Any]:
    from indexed.core.engine import engine_descriptors

    engines = {
        d.name: d for d in engine_descriptors(names, collections_path=collections_path)
    }
    details: dict[str, Any] = {}
    for name in names:
        row = _status_row(name, collections_path, workspace)
        engine = engines.get(name)
        details[name] = {
            "engine": engine.engine_version if engine else None,
            "embedding_model": engine.embedding_model if engine else None,
            "updated_time": (row.updated_time or None) if row else None,
            "freshness": row.freshness if row else None,
        }
    return details


def emit_search(
    payload: dict[str, Any],
    *,
    collections_path: str,
    workspace: Path | None,
    limits: dict[str, Any] | None,
) -> None:
    """Print the payload, or hand the envelope its extended copy."""
    if not output.active():
        if "evidence" in payload:
            import typer

            from indexed.mcp.formatting import compact_search_json

            typer.echo(compact_search_json(payload))
        else:
            output.emit(payload)
        return

    if "evidence" not in payload:
        hits = [hit for document in payload["documents"] for hit in document["hits"]]
        terms = query_terms(payload["query"])
        # Stable, so equal relevance keeps the payload's order.
        for rank, hit in enumerate(sorted(hits, key=lambda h: -h["relevance"]), 1):
            hit["rank"] = rank
            hit["matched_terms"] = matched_terms(hit["text"], terms)

    unanswered = set()
    for source in payload["sources"]:
        if source["status"] != "ok":
            unanswered.add(source["collection"])
            output.warn("collection_unavailable", source["error"])
    for entry in payload["collection_errors"]:
        if entry["collection"] not in unanswered:
            output.warn("search_option_skipped", entry["error"])

    if "evidence" in payload:
        output.set_data(payload)
        return

    names = [source["collection"] for source in payload["sources"]]
    output.set_data(
        {
            **payload,
            "collection_details": _collection_details(
                names, collections_path, workspace
            ),
            "limits": limits,
        }
    )
