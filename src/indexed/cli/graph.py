"""Open the recorded links of the active collections."""

import tempfile
import webbrowser
from pathlib import Path
from typing import Annotated, Any

import typer

from indexed.config.errors import IndexedError
from indexed.protocols.graph import GraphFilters

from . import output
from .knowledge.commands.trail import _fail

app = typer.Typer(
    help="Explore recorded links in the selected collections.", no_args_is_help=True
)


Relation = Annotated[
    list[str] | None,
    typer.Option(
        help="Stored relation such as imports, links, references, mentions or closes. Repeatable."
    ),
]
CollectionName = Annotated[
    list[str] | None, typer.Option(help="Collection name to keep. Repeatable.")
]
SourceType = Annotated[
    list[str] | None,
    typer.Option(help="Reader type such as files or github. Repeatable."),
]
Kind = Annotated[
    list[str] | None, typer.Option(help="Node kind such as file or item. Repeatable.")
]
Group = Annotated[
    list[str] | None, typer.Option(help="Viewer group such as src or Docs. Repeatable.")
]
Include = Annotated[
    list[str] | None,
    typer.Option(
        help="Include a collection-relative path prefix (whole segments). Repeatable."
    ),
]
Exclude = Annotated[
    list[str] | None,
    typer.Option(help="Exclude a path prefix even if included. Repeatable."),
]
PathRegex = Annotated[
    str | None,
    typer.Option(
        help="Match collection-relative paths with a bounded regex (max 256 characters)."
    ),
]
HideUnused = Annotated[
    bool, typer.Option("--hide-unused", help="Hide nodes without a visible edge.")
]
OverviewLimit = Annotated[int, typer.Option(help="Maximum nodes, 1 to 3000.")]


def query(
    ctx: typer.Context,
    *,
    filters: GraphFilters,
    relations: list[str] | None,
    limit: int | None,
    overview: bool = False,
    node: str | None = None,
    collection: str | None = None,
    file: str | None = None,
    depth: int | None = None,
    direction: str | None = None,
) -> dict[str, Any]:
    from indexed.cli.composition import link_scope_names, resolve_collections_context
    from indexed.core import engine

    resolved = resolve_collections_context(
        mode_override=(ctx.obj or {}).get("mode_override"), strict_selection=False
    )
    output.set_store(resolved)
    return engine.query_links(
        node,
        link_scope_names(resolved),
        str(resolved.collections_path),
        resolved.workspace,
        overview=overview,
        collection=collection,
        file=file,
        depth=depth,
        direction=direction,
        filters=filters,
        relations=relations,
        limit=limit,
    )


def write_html(html: Path, data: dict[str, Any]) -> Path:
    from indexed.core import engine

    page = engine.render_html(data)
    path = html.absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_text(page, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


@app.command("export")
def export_graph(
    ctx: typer.Context,
    json_output: bool = typer.Option(
        False, "--json", help="Use JSON for errors as well as the snapshot."
    ),
    limit: OverviewLimit = 3000,
    relation: Relation = None,
    collection_name: CollectionName = None,
    source_type: SourceType = None,
    kind: Kind = None,
    group: Group = None,
    include: Include = None,
    exclude: Exclude = None,
    path_regex: PathRegex = None,
    hide_unused: HideUnused = False,
) -> None:
    """Print an indexed.overview/1 JSON snapshot of the active collections."""
    try:
        output.emit(
            query(
                ctx,
                overview=True,
                relations=relation or None,
                filters=GraphFilters(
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
        )
    except (IndexedError, ValueError, OSError) as exc:
        _fail(exc, json_output)


@app.command("open")
def open_graph(
    ctx: typer.Context,
    launch: bool = typer.Option(True, "--open/--no-open"),
    html: Path = typer.Option(Path(".indexed/graph.html"), "--html"),
    limit: OverviewLimit = 3000,
    relation: Relation = None,
    collection_name: CollectionName = None,
    source_type: SourceType = None,
    kind: Kind = None,
    group: Group = None,
    include: Include = None,
    exclude: Exclude = None,
    path_regex: PathRegex = None,
    hide_unused: HideUnused = False,
) -> None:
    """Refresh the offline viewer from the current indexes and open it."""

    try:
        data = query(
            ctx,
            overview=True,
            relations=relation or None,
            filters=GraphFilters(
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
        if not data["nodes"]:
            details = " ".join(g["detail"] for g in data["gaps"])
            raise ValueError(
                f"No indexed nodes. Create or update a collection first. {details}"
            )
        path = write_html(html, data)
        if output.active():
            output.emit(
                {
                    "html": str(path),
                    "nodes": len(data["nodes"]),
                    "edges": len(data["edges"]),
                    "gaps": data["gaps"],
                    "truncated": data["truncated"],
                }
            )
        else:
            typer.echo(str(path))
        if launch:
            webbrowser.open(path.as_uri())
    except (IndexedError, ValueError, OSError) as exc:
        _fail(exc, False)
