"""Command registration for the Indexed CLI.

Extracted from ``app.py`` (which keeps the Typer app object, callback, lazy
service loaders, and ``main`` entry point). ``register_commands(app)`` wires
every subcommand/sub-Typer onto the app at import time, so the console-script
entry points (``indexed.cli.app:app`` / ``:main``) see a fully-populated app.
Kept lazy-free of heavy ML imports — these are the same command-module imports
app.py performed at module scope before the split.
"""

from __future__ import annotations

import typer

KNOWLEDGE_PANEL = "Collections"
CONFIG_PANEL = "Configuration and storage"
MCP_PANEL = "Agent interfaces"
LSP_PANEL = MCP_PANEL
RESOURCES_PANEL = "Resources"


def register_commands(app: typer.Typer) -> None:
    """Register every subcommand and sub-Typer onto ``app`` (idempotent-ish;
    call exactly once at ``app.py`` import time)."""
    from . import info, knowledge, runtime
    from . import install as install_cmd
    from . import install_codex as install_codex_cmd
    from . import install_opencode as install_opencode_cmd
    from .installer import GENERIC_HOSTS, HOSTS
    from .installer.agents import install_all, with_plugin
    from .installer.cli import make_command
    from .. import mcp
    from indexed.config import cli as config
    from .debug import debug as debug_command
    from .init import init as init_command
    from .lsp import lsp as lsp_command
    from .graph import app as graph_app

    app.add_typer(graph_app, name="graph", rich_help_panel=KNOWLEDGE_PANEL)

    app.command(
        "init",
        rich_help_panel="Setup",
        help="Initialize Indexed: prepare the model and build declared sources",
    )(init_command)

    app.add_typer(
        install_cmd.app,
        name="install",
        help="Connect coding agents. See install --help for hosts.",
        rich_help_panel="Setup",
    )
    # One command per host: its MCP entry, then its skills and session nudge.
    # The first three predate the registry and keep their own installers; the
    # rest are generated from `indexed.cli.installer.spec`.
    install_commands = {
        "claude-code": install_cmd.claude_code,
        "codex": install_codex_cmd.codex,
        "opencode": install_opencode_cmd.opencode,
    }
    for _host in GENERIC_HOSTS:
        install_commands[_host] = make_command(HOSTS[_host])
    for _host, _command in install_commands.items():
        _command = install_commands[_host] = with_plugin(_host, _command)
        # No explicit `help=`: typer would then drop the docstring, and the
        # docstring is where the citation for this host's path and schema lives.
        install_cmd.app.command(_host)(_command)
        app.command(f"install {_host}", hidden=True)(_command)
    install_cmd.app.callback(invoke_without_command=True)(install_all(install_commands))

    app.add_typer(
        knowledge.app,
        name="knowledge",
        help="Knowledge & Index Management Commands",
        rich_help_panel=KNOWLEDGE_PANEL,
        hidden=True,
    )
    app.add_typer(
        knowledge.app,
        name="index",
        help="Knowledge & Index Management Commands",
        rich_help_panel=KNOWLEDGE_PANEL,
        hidden=True,
    )
    app.add_typer(
        knowledge.create.app,
        name="index create",
        help="Create New Collections using Connectors",
        rich_help_panel=KNOWLEDGE_PANEL,
    )
    app.command(
        "index search",
        rich_help_panel=KNOWLEDGE_PANEL,
        help="Search one or all Collections",
    )(knowledge.search.search)
    app.command(
        "index expand",
        rich_help_panel=KNOWLEDGE_PANEL,
        help="Expand a Search Result Reference into Context",
    )(knowledge.expand.expand)
    app.command(
        "index inspect", rich_help_panel=KNOWLEDGE_PANEL, help="Inspect Collections"
    )(knowledge.inspect.inspect_collections)
    app.command(
        "index update", rich_help_panel=KNOWLEDGE_PANEL, help="Update a Collection"
    )(knowledge.update.update)
    app.command(
        "index watch",
        rich_help_panel=KNOWLEDGE_PANEL,
        help="Watch a local Collection and update it as files change",
    )(knowledge.watch.watch)
    app.command(
        "index remove",
        rich_help_panel=KNOWLEDGE_PANEL,
        help="Remove one or more Collections",
    )(knowledge.remove.remove)

    # Short aliases (hidden — not shown in help)
    app.add_typer(knowledge.create.app, name="create", hidden=True)
    app.command("search", hidden=True)(knowledge.search.search)
    app.command("expand", hidden=True)(knowledge.expand.expand)
    app.command("inspect", hidden=True)(knowledge.inspect.inspect_collections)
    app.command("update", hidden=True)(knowledge.update.update)
    app.command("watch", hidden=True)(knowledge.watch.watch)
    app.command("remove", hidden=True)(knowledge.remove.remove)

    app.add_typer(
        config.app,
        name="config",
        help="Manage Configuration",
        rich_help_panel="Config Management",
        hidden=True,
    )
    app.command(
        "config get", rich_help_panel=CONFIG_PANEL, help="Get A Configuration Value"
    )(config.get_config)
    app.command(
        "config set", rich_help_panel=CONFIG_PANEL, help="Set Configuration Values"
    )(config.set_config)
    app.command(
        "config list", rich_help_panel=CONFIG_PANEL, help="List Resolved Configuration"
    )(config.list_config)
    app.command(
        "config validate", rich_help_panel=CONFIG_PANEL, help="Validate Configuration"
    )(config.validate)

    app.add_typer(runtime.app, name="runtime", rich_help_panel=CONFIG_PANEL)

    app.add_typer(
        mcp.app,
        name="mcp",
        help="Start MCP Server For AI Integration",
        rich_help_panel=MCP_PANEL,
        hidden=True,
    )
    app.command("mcp run", rich_help_panel=MCP_PANEL, help="Run The MCP Server")(
        mcp.run
    )
    app.command(
        "mcp dev",
        rich_help_panel=MCP_PANEL,
        help="Run MCP Server In Development Mode With Inspector",
    )(mcp.dev)
    app.command(
        "mcp inspect", rich_help_panel=MCP_PANEL, help="Inspect MCP Server Capabilities"
    )(mcp.inspect)

    app.command(
        "lsp",
        rich_help_panel=LSP_PANEL,
        help="Serve the Index Over the Language Server Protocol (stdio)",
    )(lsp_command)

    app.add_typer(
        info.app,
        name="info",
        help="Resources Commands",
        rich_help_panel=RESOURCES_PANEL,
        hidden=True,
    )
    app.command(
        "docs", rich_help_panel=RESOURCES_PANEL, help="Open Documentation in Browser"
    )(info.docs)
    app.command(
        "license", rich_help_panel=RESOURCES_PANEL, help="Display License and Terms"
    )(info.license_terms)

    app.command("debug", hidden=True)(debug_command)
