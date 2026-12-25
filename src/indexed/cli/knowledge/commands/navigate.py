"""CLI and MCP navigation for scoped, published checkout generations."""

from pathlib import Path
import typer

from indexed.config import provider_executable
from indexed.config.checkout_generations import lease_checkout
from indexed.config.errors import IndexedError
from indexed.core import engine
from indexed.protocols.navigation import workspace_path
from ... import output
from ...utils.simple_output import print_json


def navigate_scoped(
    workspace: Path,
    collections: Path,
    collection: str,
    path: str,
    line: int,
    character: int,
    relation: str,
    depth: int,
    results: int,
) -> dict:
    from indexed.cli.composition import navigation_policy
    from indexed.lsp.providers import LANGUAGES, navigate_file

    engine.validate_collection_name(collection)
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Expected repository-relative source path")
    language = LANGUAGES.get(relative.suffix, "").removesuffix("react")
    if not language:
        return {"edges": [], "continuation": "unsupported"}
    key = f"INDEXED__DEVELOPER__{language.upper()}_SERVER"
    executable = provider_executable(language)
    if not Path(executable).is_absolute():
        raise ValueError(f"Configure an absolute language server executable in {key}")
    store = collections / collection
    if store.is_symlink():
        raise ValueError("Collection must not be a symlink")
    with lease_checkout(workspace, store) as (directory, context):
        if not context:
            raise ValueError("Navigation requires a managed checkout")
        uri = (context.root / relative).as_uri()
        file = workspace_path(context.root / context.source_path, uri)
        if not file.is_file():
            raise ValueError("Expected a file in the selected checkout")
        position = {"uri": uri, "line": line, "character": character}
        return navigate_file(
            context,
            position,
            relation,
            {"depth": depth, "results": results},
            executable=executable,
            allow=navigation_policy(context, directory),
        )


def navigate(
    ctx: typer.Context,
    path: str,
    collection: str = typer.Option(..., "--collection", "-c"),
    line: int = typer.Option(..., min=0),
    character: int = typer.Option(..., min=0),
    relation: str = typer.Option("definition"),
    depth: int = typer.Option(1, min=1, max=8),
    results: int = typer.Option(50, min=1, max=200),
) -> None:
    """Follow semantic edges in a checkout. Positions are zero-based UTF-16. Returns JSON."""
    from indexed.cli.composition import resolve_collections_context

    try:
        resolved = resolve_collections_context(
            mode_override=(ctx.obj or {}).get("mode_override")
        )
        output.set_store(resolved)
        if resolved.selection is not None and collection not in resolved.selection:
            raise ValueError("Collection outside workspace scope")
        payload = navigate_scoped(
            resolved.workspace,
            Path(resolved.collections_path),
            collection,
            path,
            line,
            character,
            relation,
            depth,
            results,
        )
    except (ValueError, OSError, IndexedError) as error:
        if output.active():
            if isinstance(error, ValueError):
                output.fail("usage_error", output.clean_external(str(error)))
            output.fail_exception(error, exit_code=1)
        print_json({"error": str(error)})
        raise typer.Exit(1) from error
    output.emit(payload)
    if payload["continuation"] in {"stale", "unsupported", "failed", "cancelled"}:
        output.error("collection_unavailable", f"Navigation {payload['continuation']}.")
        raise typer.Exit(1)
