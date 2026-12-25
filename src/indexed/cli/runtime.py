"""Controls for the local search worker."""

import typer

from . import output
from .utils.simple_output import is_simple_output

app = typer.Typer(help="Inspect or stop the shared search worker.")


def _collections_path(ctx: typer.Context) -> str:
    from .composition import resolve_collections_context

    context = resolve_collections_context(
        mode_override=ctx.obj.get("mode_override"), strict_selection=False
    )
    output.set_store(context)
    return str(context.collections_path)


@app.command()
def status(
    ctx: typer.Context,
    as_json: bool = typer.Option(False, "--json", help="Print worker status as JSON."),
) -> None:
    """Show whether the search worker is running for this store."""
    from indexed.core.engine import runtime_status

    state = runtime_status(_collections_path(ctx))
    if as_json or is_simple_output():
        output.emit(state)
    elif state["running"]:
        phase = "ready" if state["ready"] else "starting"
        typer.echo(
            f"Search worker {state['pid']} {phase} · {state['searches']} searches"
        )
    else:
        typer.echo("Search worker is stopped.")


@app.command()
def stop(ctx: typer.Context) -> None:
    """Stop the worker. The next search can start it again."""
    from indexed.core.engine import stop_runtime

    stopped = stop_runtime(_collections_path(ctx))
    if is_simple_output():
        output.emit({"stopped": stopped})
    else:
        typer.echo("Search worker stopped." if stopped else "No worker stopped.")
