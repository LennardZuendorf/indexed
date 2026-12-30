"""List what links to and from a node, as text, JSON or a graph page.

``--json`` prints the ``indexed.links/1`` payload MCP ``links`` returns.
Titles and quotes are untrusted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer

from indexed.config.errors import IndexedError

from ... import graph, output
from ...utils.components.theme import get_dim_style, get_heading_style
from ...utils.console import console
from .trail import _fail, _gaps, _label, _line, _proof

app = typer.Typer()


def _render(payload: dict[str, Any]) -> None:
    from indexed.core.engine import edge_label

    nodes = payload["nodes"]

    def named(node_id: str) -> str:
        status = nodes[node_id]["status"]
        suffix = "" if status == "resolved" else f" ({status})"
        return f"{_label(payload, node_id)}{suffix}"

    dim = get_dim_style()
    _line(named(payload["center"]), get_heading_style())
    _line(f"  {payload['center']}", dim)
    listed = {payload["center"]}
    for edge in payload["edges"]:
        console.print()
        _line(
            f"{named(edge['from'])} --{edge_label(nodes, edge)}--> {named(edge['to'])}"
        )
        for end in (edge["from"], edge["to"]):
            if end not in listed:
                listed.add(end)
                _line("  " + "  ".join(filter(None, (end, nodes[end]["url"]))), dim)
        _proof(payload, edge)
    if not payload["edges"]:
        _line("No recorded links.")
    _gaps(payload["gaps"])
    if payload["truncated"]:
        _line("More links exist; try --relation, --depth or another node.", dim)


@app.command()
def links(
    ctx: typer.Context,
    node: str | None = typer.Argument(
        None, help="A node id, GitHub URL, owner/repo#12 or ticket key"
    ),
    depth: int = typer.Option(1, "--depth", help="Hops to follow, 1 to 3"),
    collection: str | None = typer.Option(
        None, help="Collection for --file, instead of NODE."
    ),
    file: str | None = typer.Option(
        None, help="Collection-relative file path for --collection."
    ),
    direction: str = typer.Option("both", help="Follow in, out or both directions."),
    limit: int | None = typer.Option(
        None, help="Maximum nodes including the seed, 1 to 100 (default 100)."
    ),
    relation: graph.Relation = None,
    collection_name: graph.CollectionName = None,
    source_type: graph.SourceType = None,
    kind: graph.Kind = None,
    group: graph.Group = None,
    include: graph.Include = None,
    exclude: graph.Exclude = None,
    path_regex: graph.PathRegex = None,
    hide_unused: graph.HideUnused = False,
    json_output: bool = typer.Option(
        False, "--json", help="Print the indexed.links/1 payload"
    ),
    html: Path | None = typer.Option(
        None, "--html", help="Also write an offline graph page to this file"
    ),
) -> None:
    """Show what links to and from a pull request, issue, commit, file or URL."""

    try:
        payload = graph.query(
            ctx,
            node=node,
            collection=collection,
            file=file,
            depth=depth,
            direction=direction,
            relations=relation or None,
            filters=graph.GraphFilters(
                collections=collection_name or None,
                source_types=source_type or None,
                kinds=kind or None,
                groups=group or None,
                include=include or None,
                exclude=exclude or None,
                path_regex=path_regex,
                hide_unused=hide_unused,
            ),
            limit=limit,
        )
        if html is not None:
            graph.write_html(html, payload)
    except (IndexedError, ValueError, OSError) as exc:
        _fail(exc, json_output)

    if json_output or output.active():
        output.emit(payload)
    else:
        _render(payload)
        if html is not None:
            _line(f"Graph written to {html}")


__all__ = ["app", "links"]
