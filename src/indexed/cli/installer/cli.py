"""The `indexed install <host>` commands for the generic hosts.

One factory builds each command from its descriptor, so the six hosts that
follow the descriptor path share a single implementation and a single set of
options. The three hosts that shipped earlier keep their own commands (and
their own host-specific extras), but they are registered next to these, from
the same registry, so `indexed install --help` is the list of supported hosts.
"""

from __future__ import annotations

from typing import Callable, Optional

import typer

from indexed.cli.installer import engine
from indexed.cli.installer.spec import HostSpec

InstallCommand = Callable[..., None]


def make_command(spec: HostSpec) -> InstallCommand:
    """Build the Typer command for one descriptor.

    The docstring is the command's help text: it names the file that will be
    written, says that other settings are preserved, and cites the host's own
    documentation — the same citation the descriptor carries, so a user reading
    `--help` can check the schema without trusting us.
    """

    def command(
        dry_run: bool = typer.Option(
            False,
            "--dry-run",
            help="Print what would be written and change nothing.",
        ),
        home: Optional[str] = typer.Option(
            None,
            "--home",
            help="HOME the MCP server runs with; collections live in HOME/.indexed "
            "(default: your HOME).",
        ),
        force: bool = typer.Option(
            False,
            "--force",
            help="Replace an existing entry at this host's MCP key that points "
            "somewhere else.",
        ),
        remove: bool = typer.Option(
            False,
            "--remove",
            help="Remove the indexed entry this installer added, leaving the rest "
            "of your configuration untouched (this is the uninstall).",
        ),
        workspace: Optional[str] = typer.Option(
            None,
            "--workspace",
            "-w",
            help=(
                "Repository to scope this server to (the directory holding "
                "indexed.toml). A first install defaults to the repository you "
                "run this from; a re-run keeps the existing one. Written as "
                "INDEXED_WORKSPACE so clients without MCP roots work."
            ),
        ),
    ) -> None:
        engine.run(
            spec,
            dry_run=dry_run,
            home=home,
            force=force,
            remove=remove,
            workspace=workspace,
        )

    command.__name__ = "install_" + spec.name.replace("-", "_")
    command.__doc__ = _docstring(spec)
    return command


def _docstring(spec: HostSpec) -> str:
    file_hint = spec.config_paths[0] if not spec.platforms else "the per-platform file"
    extras = (
        ""
        if spec.name == "claude-desktop"
        else "\n    Also installs the indexed skills and, where the host supports it, a"
        "\n    session-start nudge; --remove takes them out again."
    )
    return f"""Register the indexed MCP server with {spec.title}.

    Writes one stdio server entry at {spec.server_key_label} in
    {file_hint} ({spec.config_format}), merging it into the file the host
    already reads: other servers, settings and comments are preserved.{extras}
    The entry carries INDEXED_WORKSPACE, the repository the first install was
    run from (or --workspace): the server's default scope for a client that does
    not answer MCP roots. A client that does answer roots keeps its own
    per-request scope. Safe to run again - an existing install is left as it
    is - and --remove takes exactly the indexed entry back out.

    \\b
    Source for the path and the schema: {spec.docs}

    \\b
    Examples:
        indexed install {spec.name}            # Register the MCP server
        indexed install {spec.name} --dry-run  # Show the plan first
        indexed install {spec.name} --remove   # Undo, keep everything else
    """


__all__ = ["InstallCommand", "make_command"]
