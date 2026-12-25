"""``indexed lsp`` — the Language Server Protocol entry point.

The command itself is deliberately thin (resolve storage, hand the facade to the
server); the protocol and the payload builders live in ``indexed.lsp``, where
they are tested without an editor or a terminal.

stdout belongs to the protocol: while the server runs, every other byte on it
would corrupt a frame. Log records already go to stderr, and nothing here
prints.
"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import TYPE_CHECKING, Annotated

import typer

from loguru import logger
from indexed.config import provider_executable
from indexed.config.developer import get_developer_config

if TYPE_CHECKING:
    from indexed.cli.composition import CliContext
    from indexed.lsp.history import TrailFor


def history_reader(context: CliContext) -> TrailFor:
    """``trail_for`` over the language server's own selection."""
    from indexed.cli.composition import link_scope_names
    from indexed.cli.links_wiring import holds_file, make_trail_for

    def trail_for(uri: str, line: int):
        # Naming the scope reads every manifest, so ask only when it is used.
        if not get_developer_config().history:
            return None
        store = str(context.collections_path)
        if context.selection is None and not holds_file(uri, store, context.workspace):
            return None
        # Resolved per request: a collection built mid-session must count.
        reader = make_trail_for(
            link_scope_names(context),
            store,
            context.workspace,
        )
        return reader(uri, line)

    return trail_for


def lsp(
    ctx: typer.Context,
    python_server: Annotated[
        Path | None,
        typer.Option(
            help="Absolute path to pyright-langserver for semantic Python LSP."
        ),
    ] = None,
    typescript_server: Annotated[
        Path | None,
        typer.Option(
            help="Absolute path to typescript-language-server for semantic TypeScript LSP."
        ),
    ] = None,
    python_formatter: Annotated[
        Path | None, typer.Option(help="Absolute path to Ruff for Python formatting.")
    ] = None,
    typescript_formatter: Annotated[
        Path | None,
        typer.Option(help="Absolute path to Prettier for TypeScript formatting."),
    ] = None,
    workspace_root: Annotated[
        list[Path] | None,
        typer.Option(
            help="Permitted semantic workspace root. Repeat for multiple roots. Defaults to cwd."
        ),
    ] = None,
) -> None:
    """Serve the index over the Language Server Protocol (stdio).

    An editor speaks LSP to this process: search the knowledge base from the
    symbol palette (``workspace/symbol``) and hover a file to see what the index
    knows about it (``textDocument/hover``). stdio only.

    Examples:
        indexed lsp                     # global storage (~/.indexed)
        indexed --local lsp             # the workspace's .indexed storage
    """
    from indexed.cli.composition import resolve_collections_context
    from indexed.core.engine import start_runtime
    from indexed.lsp.backend import KnowledgeBackend
    from indexed.lsp.server import serve

    mode_override = ctx.obj.get("mode_override") if ctx.obj else None
    cli_ctx = resolve_collections_context(mode_override=mode_override)
    # stdout is the protocol: the resolver's notices go to the log (stderr),
    # never to the console.
    for notice in cli_ctx.warnings:
        logger.info(notice)
    # A repository config must never choose a command to run on its owner's behalf.
    servers = {
        k: Path(v)
        for k, v in (
            ("python", python_server or provider_executable("python")),
            ("typescript", typescript_server or provider_executable("typescript")),
        )
        if v
    }
    if servers:
        from indexed.lsp.semantic import SemanticServer

        formatters = {
            k: v
            for k, v in (
                ("python", python_formatter),
                ("typescript", typescript_formatter),
            )
            if v
        }
        semantic = SemanticServer(
            servers,
            formatters,
            workspace_root or [cli_ctx.workspace],
            sys.stdout.buffer,
            trail_for=history_reader(cli_ctx),
        )
        raise typer.Exit(semantic.serve(sys.stdin.buffer))

    start_runtime(str(cli_ctx.collections_path))
    backend = KnowledgeBackend(
        str(cli_ctx.collections_path),
        selected_names=cli_ctx.selection.names if cli_ctx.selection else None,
        workspace=cli_ctx.workspace,
    )
    raise typer.Exit(serve(backend, trail_for=history_reader(cli_ctx)))
