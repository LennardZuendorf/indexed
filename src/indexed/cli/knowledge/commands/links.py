"""List what links to and from a node, as text, JSON or a graph page.

``--json`` prints the ``indexed.links/1`` payload MCP ``links`` returns.
Titles and quotes are untrusted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer

from indexed.config.errors import IndexedError

from ... import output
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
    node: str = typer.Argument(
        ..., help="A node id, GitHub URL, owner/repo#12 or ticket key"
    ),
    depth: int = typer.Option(1, "--depth", help="Hops to follow, 1 to 3"),
    relation: list[str] | None = typer.Option(
        None,
        "--relation",
        help="Only this relation; repeatable: closes, merged_as, "
        "contains_commit, changes_path, mentions",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print the indexed.links/1 payload"
    ),
    html: Path | None = typer.Option(
        None, "--html", help="Also write an offline graph page to this file"
    ),
) -> None:
    """Show what links to and from a pull request, issue, commit, file or URL."""
    from indexed.cli.composition import link_scope_names, resolve_collections_context
    from indexed.core import engine

    try:
        resolved = resolve_collections_context(
            mode_override=(ctx.obj or {}).get("mode_override"), strict_selection=False
        )
        output.set_store(resolved)
        payload = engine.query_links(
            node,
            link_scope_names(resolved),
            str(resolved.collections_path),
            resolved.workspace,
            depth=depth,
            relations=relation,
        )
        if html is not None:
            html.write_text(engine.render_html(payload), encoding="utf-8")
    except (IndexedError, ValueError, OSError) as exc:
        _fail(exc, json_output)

    if json_output or output.active():
        output.emit(payload)
    else:
        _render(payload)
        if html is not None:
            _line(f"Graph written to {html}")


__all__ = ["app", "links"]
