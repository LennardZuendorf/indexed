"""Walk code lines to their commits, pull requests and issues.

``--json`` prints the ``indexed.trail/1`` payload MCP ``trail`` returns; the text
view is built from that same payload. Titles and quotes are untrusted.
"""

from __future__ import annotations

from pathlib import Path
from collections.abc import Callable
from typing import Any, NoReturn

import typer
from rich.text import Text

from indexed.config.errors import ConfigurationError, IndexedError
from indexed.core.result_identity import strip_control

from ... import output
from ...errors import exit_code_for, format_cli_error, mcp_error_envelope
from ...utils.components import print_error
from ...utils.components.theme import get_dim_style, get_heading_style
from ...utils.console import console
from ...utils.simple_output import print_json

app = typer.Typer()


def _line(text: str, style: str = "") -> None:
    # Text keeps Rich from reading markup; stripping keeps the terminal safe.
    clean = strip_control(text.replace("\n", " "))
    console.print(Text(clean, style=style), soft_wrap=True)


def _label(payload: dict[str, Any], node_id: str) -> str:
    node = payload["nodes"].get(node_id) or {}
    label = node.get("title") or node_id
    if node.get("kind") == "commit":
        return f"{node_id.rpartition('|')[2][:10]} {label}"
    state = node.get("state")
    return f"{label} [{state}]" if state and state != "unknown" else label


def _lines(spans: list[list[int]]) -> str:
    text = ", ".join(f"{a}" if a == b else f"{a}-{b}" for a, b in spans)
    single = len(spans) == 1 and spans[0][0] == spans[0][1]
    return f"({'line' if single else 'lines'} {text})"


def _proof(payload: dict[str, Any], edge: dict[str, Any]) -> None:
    from indexed.core.engine import proof_summary

    fields, quote, source = proof_summary(edge["proofs"])
    source = source or payload["nodes"].get(edge["from"], {}).get("url") or ""
    said = f"{fields}: {quote}" if quote else fields
    if shown := " · ".join(filter(None, (said, source))):
        _line(f"  {shown}")


def _gaps(
    gaps: list[dict[str, Any]], place: Callable[[dict[str, Any]], str] = lambda _: ""
) -> None:
    if gaps:
        console.print()
        _line("Gaps", get_heading_style())
        for gap in gaps:
            _line(f"  {gap['code']}: {gap['detail']}{place(gap)}")


def _fail(exc: Exception, json_output: bool) -> NoReturn:
    error = exc if isinstance(exc, IndexedError) else IndexedError(str(exc))
    if output.active():
        code = 1 if json_output else exit_code_for(error)
        if isinstance(exc, ValueError):  # what was asked for, not a defect
            output.fail("usage_error", output.clean_external(str(exc)), exit_code=code)
        output.fail_exception(exc, exit_code=code)
    if json_output:
        print_json(mcp_error_envelope(error))
        raise typer.Exit(1)
    print_error(format_cli_error(error))
    raise typer.Exit(exit_code_for(error))


def _render(payload: dict[str, Any]) -> None:
    from indexed.core.engine import edge_label

    start = payload["start"]
    first, last = start["line_start"], start["line_end"]
    span = f"{first}" if first == last else f"{first}-{last}"
    _line(f"{start['collection']} · {start['path']}:{span}", get_heading_style())
    dim = get_dim_style()
    listed: set[str] = set()
    for hop in payload["hops"]:
        console.print()
        head = (
            f"{_label(payload, hop['from'])} "
            f"--{edge_label(payload['nodes'], hop)}--> "
            f"{_label(payload, hop['to'])}"
        )
        if hop["relation"] == "last_changed":
            head += f" {_lines(hop['lines'])}"
        _line(head)
        for end in (hop["from"], hop["to"]):
            node = payload["nodes"].get(end) or {}
            if end in listed or node.get("kind") == "file":
                continue
            listed.add(end)
            # The id is what `links` accepts; the address is what a reader opens.
            _line("  " + "  ".join(filter(None, (end, node.get("url")))), dim)
        _proof(payload, hop)
    _gaps(
        payload["gaps"],
        lambda gap: f" ({_label(payload, gap['at'])})" if gap["at"] else "",
    )
    if payload["omitted"]:
        _line(f"{payload['omitted']} more commits not shown", get_dim_style())


@app.command()
def trail(
    ctx: typer.Context,
    collection: str = typer.Argument(..., help="A managed code collection"),
    target: str = typer.Argument(
        ...,
        help="repository-root-relative path:line (one-based) or a reference "
        "from `index search`",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print the indexed.trail/1 payload"
    ),
) -> None:
    """Show which commit, pull request and issue explain a line of code."""
    from indexed.cli.composition import link_scope_names, resolve_collections_context
    from indexed.cli.trail_target import trail_scoped

    try:
        resolved = resolve_collections_context(
            mode_override=(ctx.obj or {}).get("mode_override"), strict_selection=False
        )
        output.set_store(resolved)
        names = link_scope_names(resolved)
        if resolved.selection is not None and collection not in names:
            raise ConfigurationError("Collection outside workspace scope.")
        payload = trail_scoped(
            resolved.workspace,
            resolved.collections_path,
            names,
            collection,
            target,
            cwd=Path.cwd(),
        )
    except (IndexedError, ValueError, OSError) as exc:
        _fail(exc, json_output)

    if json_output or output.active():
        output.emit(payload)
    else:
        _render(payload)


__all__ = ["app", "trail"]
