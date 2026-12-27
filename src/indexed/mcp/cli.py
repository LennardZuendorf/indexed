"""MCP server command for indexed.

Runs the FastMCP server to expose indexed collections to AI agents.
"""

import asyncio
import json
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, cast

import typer

from indexed.cli import output
from indexed.cli.help import IndexedGroup
from rich.text import Text

from indexed.cli.utils.components import (
    create_summary,
    get_heading_style,
    print_error,
    print_success,
)
from indexed.cli.utils.components.info_row import print_fact_rows
from indexed.cli.utils.components.theme import locator_heading
from indexed.cli.utils.console import console

_HTTP_LIKE_TRANSPORTS: tuple = ("http", "sse", "streamable-http")
app = typer.Typer(cls=IndexedGroup, help="Start MCP server for AI agent integration")


def _build_inspect_summary(
    name: str,
    fastmcp_version: str,
    mcp_version: str,
    tools: List[Any],
    resources: List[Any],
    templates: List[Any],
    prompts: List[Any],
) -> Dict[str, Any]:
    """Build a summary dict from in-memory FastMCP component lists."""
    return {
        "name": name,
        "fastmcp_version": fastmcp_version,
        "mcp_version": mcp_version,
        "website_url": None,
        "tools_count": len(tools),
        "resources_count": len(resources) + len(templates),
        "prompts_count": len(prompts),
        "templates_count": len(templates),
    }


def _print_inspect_heading() -> None:
    console.print()
    console.print(
        f"[{get_heading_style()}]MCP Server Inspection[/{get_heading_style()}]"
    )
    console.print()


def _print_inspect_summary(summary: Dict[str, Any]) -> None:
    total = (
        summary["tools_count"] + summary["resources_count"] + summary["prompts_count"]
    )
    console.print(
        create_summary(
            "MCP Server",
            f"{total} components ({summary['tools_count']} tools, "
            f"{summary['resources_count']} resources, "
            f"{summary['prompts_count']} prompts, "
            f"{summary['templates_count']} templates)",
        )
    )
    console.print()


def _display_mcp_inspect(summary: Dict[str, Any]) -> None:
    """Render the server identity and component counts."""
    console.print(locator_heading("MCP Server Inspection", target=console))
    console.print(Text("  Server Info", style="bold"))
    print_fact_rows(
        console,
        [
            ("Name", summary["name"]),
            ("FastMCP Version", summary["fastmcp_version"]),
            ("MCP Standard Version", summary["mcp_version"]),
            ("Website", summary["website_url"] or "(not set)"),
        ],
        indent=4,
    )
    console.print()
    console.print(Text("  MCP Components", style="bold"))
    print_fact_rows(
        console,
        [
            ("Available Tools", str(summary["tools_count"])),
            ("Available Resources", str(summary["resources_count"])),
            ("Available Prompts", str(summary["prompts_count"])),
            ("Available Templates", str(summary["templates_count"])),
        ],
        indent=4,
    )
    console.print()
    _print_inspect_summary(summary)


def _display_mcp_inspect_json(summary: Dict[str, Any]) -> None:
    """Render inspection summary as JSON for simple-output mode."""
    from rich.syntax import Syntax

    _print_inspect_heading()
    json_str = json.dumps(summary, indent=2)
    syntax = Syntax(json_str, "json", theme="monokai", background_color="default")
    console.print(syntax)
    console.print()
    _print_inspect_summary(summary)


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    workspace: Optional[str] = typer.Option(
        None,
        "--workspace",
        "-w",
        help=(
            "Repository this server is scoped to (the directory holding "
            "indexed.toml). Overrides INDEXED_WORKSPACE, the client's MCP roots "
            "and the working-directory fallback. Without a file there, a root's "
            "own indexed.toml still applies."
        ),
    ),
) -> None:
    """Start the MCP server for AI agent integration.

    Without a subcommand, defaults to `run` on stdio. Use `mcp run` explicitly
    when transport/host/port/log-level configuration is needed.

    Examples:
        indexed mcp                         # stdio, default config
        indexed mcp --workspace ~/src/app   # scope a roots-less client
        indexed mcp run --transport http    # see `mcp run --help` for options
        indexed mcp dev                     # MCP Inspector
        indexed mcp inspect                 # capability summary
    """
    if ctx.invoked_subcommand is None:
        run_impl(workspace=workspace)


def run_impl(
    transport: str = "stdio",
    host: Optional[str] = None,
    port: Optional[int] = None,
    log_level: Optional[str] = None,
    show_banner: bool = True,
    workspace: Optional[str] = None,
) -> None:
    """Run the MCP server using FastMCP Python API directly.

    ``workspace`` is the explicit scope for every request this process serves;
    it is recorded before FastMCP starts so no request can race the setting.
    """
    from indexed.core.facade_config import MCPConfig
    from indexed.cli.composition import register_app_config
    from indexed.config import get_collections_path, get_config, get_global_root
    from indexed.core.engine import start_runtime

    from .scope import set_explicit_workspace

    if transport != "stdio" and transport not in _HTTP_LIKE_TRANSPORTS:
        raise typer.BadParameter(
            f"Invalid transport {transport!r}; expected one of "
            f"'stdio', {', '.join(repr(t) for t in _HTTP_LIKE_TRANSPORTS)}"
        )

    set_explicit_workspace(Path(workspace).expanduser() if workspace else None)

    cfg_host: str = "127.0.0.1"
    cfg_port: int = 8000
    cfg_log_level: str = "INFO"

    try:
        config_service = get_config()
        register_app_config(config_service)
        mcp_cfg = config_service.bind().get(MCPConfig)
        cfg_host = mcp_cfg.host
        cfg_port = mcp_cfg.port
        cfg_log_level = mcp_cfg.log_level
    except Exception:
        pass

    effective_host: str = host if host is not None else cfg_host
    effective_port: int = port if port is not None else cfg_port
    effective_log_level: str = log_level if log_level is not None else cfg_log_level

    # Overlap worker warm-up with the FastMCP import.
    start_runtime(str(get_collections_path(get_global_root())))
    from .server import mcp

    if transport == "stdio":
        mcp.run(
            transport="stdio", show_banner=show_banner, log_level=effective_log_level
        )
    else:
        mcp.run(
            transport=cast(Literal["http", "sse", "streamable-http"], transport),
            show_banner=show_banner,
            host=effective_host,
            port=effective_port,
            log_level=effective_log_level,
        )


@app.command("run")
def run(
    transport: str = typer.Option(
        "stdio",
        "--transport",
        "-t",
        help="Transport protocol: stdio (default), http, sse, streamable-http",
    ),
    host: Optional[str] = typer.Option(
        None, "--host", "-h", help="Host to bind (HTTP/SSE/streamable-http)"
    ),
    port: Optional[int] = typer.Option(
        None, "--port", "-p", help="Port to bind (HTTP/SSE/streamable-http)"
    ),
    log_level: Optional[str] = typer.Option(
        None, "--log-level", help="Log level (DEBUG, INFO, WARNING, ERROR)"
    ),
    no_banner: bool = typer.Option(
        False, "--no-banner", help="Disable the startup banner display"
    ),
    workspace: Optional[str] = typer.Option(
        None,
        "--workspace",
        "-w",
        help=(
            "Repository this server is scoped to (the directory holding "
            "indexed.toml). Overrides INDEXED_WORKSPACE, the client's MCP roots "
            "and the working-directory fallback. Without a file there, a root's "
            "own indexed.toml still applies."
        ),
    ),
) -> None:
    """Run the MCP server.

    Examples:
        indexed mcp run
        indexed mcp run --workspace ~/src/app
        indexed mcp run --transport http --port 8000
        indexed mcp run --log-level DEBUG
    """
    run_impl(
        transport=transport,
        host=host,
        port=port,
        log_level=log_level,
        show_banner=not no_banner,
        workspace=workspace,
    )


def dev_impl(
    ui_port: Optional[int] = None,
    server_port: Optional[int] = None,
    inspector_version: Optional[str] = None,
) -> None:
    """Launch MCP Inspector against the indexed server via fastmcp dev inspector.

    Invokes fastmcp via `python -m fastmcp.cli` so the running interpreter's
    site-packages is used — works whether indexed is installed as a uv tool
    (isolated venv, `fastmcp` console script not on PATH) or run from the
    workspace via `uv run`. Server discovery relies on `fastmcp.json` at the
    repo root; run this command from the repo root.
    """
    cmd: List[str] = [sys.executable, "-m", "fastmcp.cli", "dev", "inspector"]
    if ui_port is not None:
        cmd.extend(["--ui-port", str(ui_port)])
    if server_port is not None:
        cmd.extend(["--server-port", str(server_port)])
    if inspector_version is not None:
        cmd.extend(["--inspector-version", inspector_version])

    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        print_error(f"fastmcp dev exited with error: {e}")
        raise typer.Exit(1)
    except FileNotFoundError:
        print_error(
            "Python interpreter or fastmcp module not found. "
            "Reinstall the indexed wheel."
        )
        raise typer.Exit(1)


@app.command("dev")
def dev(
    ui_port: Optional[int] = typer.Option(
        None, "--ui-port", help="Port for the MCP Inspector UI"
    ),
    server_port: Optional[int] = typer.Option(
        None, "--server-port", help="Port for the MCP Inspector Proxy server"
    ),
    inspector_version: Optional[str] = typer.Option(
        None, "--inspector-version", help="Version of the MCP Inspector to use"
    ),
) -> None:
    """Run MCP server in development mode with MCP Inspector.

    Examples:
        indexed mcp dev
        indexed mcp dev --ui-port 3000 --server-port 8001
    """
    dev_impl(
        ui_port=ui_port,
        server_port=server_port,
        inspector_version=inspector_version,
    )


def inspect_impl() -> None:
    """Inspect MCP server capabilities by introspecting the in-memory mcp object."""
    from .server import mcp

    try:
        import fastmcp as fastmcp_pkg
        import mcp as mcp_pkg

        async def gather() -> Dict[str, Any]:
            tools = await mcp.list_tools()
            resources = await mcp.list_resources()
            templates = await mcp.list_resource_templates()
            prompts = await mcp.list_prompts()
            return {
                "tools": tools,
                "resources": resources,
                "templates": templates,
                "prompts": prompts,
            }

        components = asyncio.run(gather())
        summary = _build_inspect_summary(
            name=mcp.name,
            fastmcp_version=getattr(fastmcp_pkg, "__version__", "Unknown"),
            mcp_version=getattr(mcp_pkg, "__version__", "Unknown"),
            tools=components["tools"],
            resources=components["resources"],
            templates=components["templates"],
            prompts=components["prompts"],
        )
    except Exception as e:
        print_error(f"Failed to inspect MCP server: {e}")
        raise typer.Exit(1)

    from indexed.cli.utils.simple_output import is_simple_output

    if output.active():
        output.set_data(summary)
    elif is_simple_output():
        _display_mcp_inspect_json(summary)
    else:
        _display_mcp_inspect(summary)


@app.command("inspect")
def inspect() -> None:
    """Inspect MCP server capabilities and display tools, resources, and prompts."""
    inspect_impl()


@app.command("docs", rich_help_panel="Resources")
def docs() -> None:
    """Open MCP documentation in browser."""
    url = "https://indexed.ignitr.dev/docs/mcp"
    if output.active():
        output.set_data({"url": url, "opened": False})
        return
    try:
        webbrowser.open(url)
        console.print()
        print_success(f"Opening MCP documentation in browser...\n  {url}")
        console.print()
    except Exception as e:
        console.print()
        print_error(f"Failed to open browser: {e}\nVisit manually: {url}")
        console.print()
        raise typer.Exit(1)


def cli_main() -> None:
    """Entry point for the CLI application."""
    from indexed.cli.usage_errors import run_cli

    run_cli(app, sys.argv[1:])


if __name__ == "__main__":
    cli_main()
