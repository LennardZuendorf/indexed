"""Search and open Git evidence for one managed, scoped code collection."""

from pathlib import Path
from typing import Any

import typer
from rich.text import Text

from indexed.config.checkout_generations import lease_checkout
from indexed.config.developer import get_developer_config
from indexed.config.errors import ConfigurationError, IndexedError
from indexed.core import engine
from indexed.core.result_identity import strip_control
from ... import output
from ...utils.console import console
from ...utils.simple_output import print_json

app = typer.Typer(help="Search Git history and open pinned diff evidence.")


def _run(
    ctx: typer.Context,
    collection: str,
    json_output: bool,
    *,
    query: str | None = None,
    limit: int = 10,
    handle: str = "",
    semantic: bool = False,
) -> None:
    from indexed.cli.composition import resolve_collections_context

    try:
        resolved = resolve_collections_context(
            mode_override=(ctx.obj or {}).get("mode_override")
        )
        output.set_store(resolved)
        settings = get_developer_config()
        if not settings.history:
            raise ConfigurationError(
                "Enable developer.history and update the code index first."
            )
        if (semantic or handle.startswith("blame:")) and not settings.semantic_history:
            raise ConfigurationError(
                "Enable developer.semantic_history and update the code index first."
            )
        output.require_usable_name(collection)
        engine.validate_collection_name(collection)
        if resolved.selection is not None and collection not in resolved.selection:
            raise ConfigurationError("Collection outside workspace scope.")
        path = Path(resolved.collections_path) / collection
        if path.is_symlink():
            raise ConfigurationError("History requires a managed collection.")
        with lease_checkout(resolved.workspace, path) as (directory, context):
            if context is None:
                raise ConfigurationError("History requires a managed checkout.")
            payload: dict[str, Any]
            if query is None:
                payload = dict(engine.open_history(context, directory, handle))
            else:
                payload = engine.search_history(
                    context, directory, query, limit, semantic=semantic
                )
    except (IndexedError, ValueError, OSError) as exc:
        if output.active():
            if isinstance(exc, ValueError):
                output.fail("usage_error", output.clean_external(str(exc)))
            output.fail_exception(exc, exit_code=1)
        payload = {"status": "error", "error": str(exc)}
    if output.active():
        output.set_data(payload)
        if payload["status"] != "ok":
            output.error(
                "collection_unavailable",
                str(payload.get("error", payload["status"])),
                "indexed index update",
            )
    elif json_output:
        print_json(payload)
    elif payload["status"] != "ok":
        console.print(Text(strip_control(payload.get("error", payload["status"]))))
    elif query is None:
        console.print(Text(strip_control(payload["diff"], keep_newlines=True)))
    else:
        for entry in payload["results"]:
            name = entry["new_path"] or entry["old_path"]
            title = entry["message"].partition("\n")[0]
            console.print(Text(strip_control(f"{entry['commit']} {name} {title}")))
            console.print(Text(entry["handle"]))
        if not payload["results"]:
            console.print("No matching Git evidence.")
        if payload["coverage"]["partial"]:
            console.print(
                Text("Partial history: " + ", ".join(payload["coverage"]["omissions"]))
            )
    if payload["status"] != "ok":
        raise typer.Exit(1)


@app.command()
def search(
    ctx: typer.Context,
    query: str,
    collection: str = typer.Option(..., "--collection", "-c"),
    limit: int = typer.Option(10, "--limit", min=1, max=100),
    semantic: bool = typer.Option(
        False,
        "--semantic",
        help="Search local blame vectors by author, change and code.",
    ),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Find commits by message, author, path or diff terms."""
    _run(ctx, collection, json_output, query=query, limit=limit, semantic=semantic)


@app.command(name="open")
def open_change(
    ctx: typer.Context,
    handle: str,
    collection: str = typer.Option(..., "--collection", "-c"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Read the exact revision and hunk or attributed lines identified by a history handle."""
    _run(ctx, collection, json_output, handle=handle)
