"""Expand a search result reference into bounded context (#219).

Thin command: resolve the one shared collections context, call the facade, and
render the same ``indexed.expand/1`` payload the MCP ``expand`` tool returns.
Machine output (``--json``) is the payload verbatim; the human view is built from
that same payload, never from a second query.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import typer
from rich.text import Text

from indexed.core.engine import expand as svc_expand
from indexed.core.result_identity import strip_control
from indexed.config.errors import IndexedError
from ...errors import exit_code_for, format_cli_error, mcp_error_envelope
from ... import output
from ...utils.components import print_error
from ...utils.components.theme import get_dim_style, get_heading_style
from ...utils.console import console
from ...utils.simple_output import print_json

app = typer.Typer()


def _locator_label(locator: Dict[str, Any]) -> str:
    """One line for where a chunk sits, from the same locator search emits."""
    kind = locator.get("kind")
    if kind == "line_span":
        path = locator.get("path")
        span = f"lines {locator.get('start_line')}-{locator.get('end_line')}"
        return f"{path} · {span}" if path else span
    if kind == "page":
        page = f"page {locator.get('page')}"
        path = locator.get("path")
        return f"{path} · {page}" if path else page
    if kind == "headings":
        headings = locator.get("headings") or []
        return " › ".join(str(value) for value in headings) or "document"
    return "document"


def _render(payload: Dict[str, Any], *, verbose: bool) -> None:
    """Render the human view from the machine payload (no second query)."""
    document = payload["document"]
    window = payload["window"]
    label = (
        document.get("document_label")
        or document.get("path")
        or document.get("url")
        or document["id"]
    )
    console.print(Text(document["collection"], style=get_heading_style()))
    console.print(
        Text(
            f"{label} · chunks {window['first_chunk']}–{window['last_chunk']} "
            f"of {document['chunk_count']}"
        )
    )
    if verbose:
        console.print(
            Text(
                f"reference: {payload['reference']} · limits: {payload['limits']}",
                style=get_dim_style(),
            )
        )
    console.print()
    for chunk in payload["chunks"]:
        label = f"[chunk {chunk['chunk']} · {chunk['role']}]"
        console.print(
            Text(f"{label} {_locator_label(chunk['locator'])}"),
            style=get_dim_style(),
        )
        console.print(Text(strip_control(chunk["text"], keep_newlines=True)))


@app.command()
def expand(
    ctx: typer.Context,
    reference: Optional[str] = typer.Argument(
        None, help="A result reference from `index search`"
    ),
    before: int = typer.Option(
        1, "--before", "-b", help="Chunks of context before the match"
    ),
    after: int = typer.Option(
        1, "--after", "-a", help="Chunks of context after the match"
    ),
    max_chunks: Optional[int] = typer.Option(
        None, "--max-chunks", help="Hard cap on chunks returned"
    ),
    max_chars: Optional[int] = typer.Option(
        None, "--max-chars", help="Hard cap on returned characters"
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print the indexed.expand/1 payload"
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Show the reference and limits"
    ),
) -> None:
    """Expand a reference from search into the match plus bounded context."""
    from indexed.cli.composition import resolve_collections_context

    if reference is None:
        from ...wizards import ask_reference

        reference = ask_reference(ctx)

    try:
        mode_override = ctx.obj.get("mode_override") if ctx.obj else None
        resolved = resolve_collections_context(
            mode_override=mode_override, strict_selection=False
        )
        output.set_store(resolved)
        selection = getattr(resolved, "selection", None)
        if selection is not None:
            from indexed.protocols.reference import decode_reference
            from indexed.config.errors import ConfigurationError

            try:
                ref = decode_reference(reference)
            except ValueError:
                ref = None  # The facade renders malformed references.
            if ref and ref.generation and ref.collection not in selection:
                if output.active():
                    output.fail(
                        "collection_unavailable",
                        "Checkout collection outside workspace scope.",
                        exit_code=1 if json_output else 2,
                    )
                raise ConfigurationError("Checkout collection outside workspace scope.")
        payload = svc_expand(
            reference,
            before=before,
            after=after,
            max_chunks=max_chunks,
            max_chars=max_chars,
            collections_path=str(resolved.collections_path),
            workspace=getattr(resolved, "workspace", None),
        )
    except IndexedError as exc:
        if output.active():
            output.fail_exception(exc, exit_code=1 if json_output else None)
        if json_output:
            print_json(mcp_error_envelope(exc))
            raise typer.Exit(1)
        print_error(format_cli_error(exc))
        raise typer.Exit(exit_code_for(exc))

    if json_output or output.active():
        output.emit(payload)
    else:
        _render(payload, verbose=verbose)


__all__ = ["app", "expand"]
