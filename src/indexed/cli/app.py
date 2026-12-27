"""Indexed CLI application - stateless commands backed by services."""

# Process-wide env vars — must be set before any third-party imports.
# Fix OpenMP threading on macOS; suppress noisy third-party output.
import os

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("ORT_LOGGING_LEVEL", "3")

import warnings

warnings.filterwarnings("ignore", message="builtin type Swig.*")
import sys  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Optional  # noqa: E402

import typer  # noqa: E402
from indexed.config.errors import IndexedError  # noqa: E402

from indexed.utils import bootstrap_logging, get_current_log_level  # noqa: E402

from . import output as machine  # noqa: E402
from .help import IndexedRootGroup  # noqa: E402
from .utils.banner import print_indexed_banner, should_print_banner  # noqa: E402
from .utils.components.alerts import print_error  # noqa: E402
from .utils.components.theme import (  # noqa: E402
    get_dim_style,
    get_error_style,
    locator_heading,
    get_info_style,
    get_success_style,
    get_warning_style,
)
from .utils.console import log_console as _log_console  # noqa: E402
from .utils.console import console  # noqa: E402

# Single source of truth for level → Rich style mapping. New themes change
# theme.py; logging picks them up automatically.
THEME_STYLES: dict[str, str] = {
    "TRACE": get_dim_style(),
    "DEBUG": get_dim_style(),
    "INFO": get_info_style(),
    "SUCCESS": get_success_style(),
    "WARNING": get_warning_style(),
    "ERROR": get_error_style(),
    "CRITICAL": get_error_style(),
}


#: What bare ``indexed`` suggests.
_NEXT_COMMANDS = (
    ("init", "Prepare storage and models"),
    ("index create", "Build a collection"),
    ("index search", "Find a passage"),
    ("install", "Connect a coding agent"),
)


def _version_callback(value: bool) -> None:
    """Print the installed distribution version and exit (``--version``).

    Bare version only (``0.0.11``), no prefix: the release checklist and any
    script compare it verbatim, and typer's default ``<prog>, version <v>``
    text would need trimming by every caller. Eager, so it answers before any
    other option is validated and long before the command tree resolves.
    """
    if not value:
        return
    from indexed.utils.version import installed_version

    if machine.active():
        machine.set_data({"version": installed_version()})
    else:
        typer.echo(installed_version())
    raise typer.Exit()


app = typer.Typer(
    cls=IndexedRootGroup,
    add_completion=True,
    help="One local-first index over code, docs, issues and wikis, served to coding agents over MCP and CLI.",
    rich_markup_mode="rich",
    pretty_exceptions_enable=True,
    context_settings={"help_option_names": ["--help"]},
)


@app.callback(invoke_without_command=True)
def _init_app(
    ctx: typer.Context,
    show_version: bool = typer.Option(
        False,
        "--version",
        help="Show the installed version and exit",
        is_eager=True,
        callback=_version_callback,
    ),
    local: bool = typer.Option(
        False,
        "--local",
        help="Use local .indexed/ storage instead of global ~/.indexed/",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="Enable verbose (INFO) logging",
        rich_help_panel="Debug Options",
    ),
    log_level: Optional[str] = typer.Option(
        None,
        "--log-level",
        help="Set logging level (DEBUG, INFO, WARNING, ERROR)",
        case_sensitive=False,
        show_choices=True,
        rich_help_panel="Debug Options",
    ),
    json_logs: bool = typer.Option(
        False,
        "--json-logs",
        help="Output logs as JSON",
        rich_help_panel="Debug Options",
    ),
    simple_output: bool = typer.Option(
        False,
        "--simple-output",
        help="Machine-readable JSON output (for programmatic use)",
    ),
    engine: Optional[str] = typer.Option(
        None,
        "--engine",
        help="Confirm the collection engine (v2)",
    ),
    output: str = typer.Option(
        "text",
        "--output",
        help="Output format: text, or json (the indexed.cli/1 envelope; "
        "also INDEXED_OUTPUT=json)",
    ),
) -> None:
    """Initialize logging and handle storage flags. ConfigService is deferred to commands."""
    from indexed.config import get_collections_path, get_global_root

    ctx.ensure_object(dict)
    # `json` is acted on before parsing (output_runner); only the value is checked.
    if isinstance(output, str) and output.lower() not in ("text", "json"):
        raise typer.BadParameter("use 'text' or 'json'", param_hint="--output")
    # A stdio server owns stdout; `main` reports errors through this console.
    console.stderr = ctx.meta.get("indexed.protocol_stdout") is True
    if ctx.invoked_subcommand == "init":
        # Debug logging can create the root before init prepares storage.
        ctx.obj["first_init"] = not get_collections_path(get_global_root()).is_dir()
    if simple_output:
        from .utils.simple_output import set_simple_output

        set_simple_output(True)

    from .utils.simple_output import is_simple_output

    # Bare `indexed` (no subcommand) answers with the wordmark — and only for a
    # human at a wide enough terminal: never piped, under a machine payload, or
    # in CI. Root --help uses the same banner gate.
    if ctx.invoked_subcommand is None and not ctx.resilient_parsing:
        if machine.active():
            machine.set_data(
                {
                    "commands": [
                        {"command": f"indexed {name}", "summary": summary}
                        for name, summary in _NEXT_COMMANDS
                    ]
                    + [{"command": "indexed --help", "summary": "All commands"}]
                }
            )
            return
        if should_print_banner(json_mode=is_simple_output()):
            print_indexed_banner()
        if not is_simple_output():
            console.print(
                locator_heading(
                    "indexed", "Local-first search for code and docs", target=console
                )
            )
            for name, summary in _NEXT_COMMANDS:
                console.print(f"  {name:<14}{summary}", highlight=False)
            console.print("\n  indexed --help", highlight=False)
        return

    env_level = os.getenv("INDEXED_LOG_LEVEL")
    resolved_level = log_level or ("INFO" if verbose else None) or env_level
    level = resolved_level.upper() if resolved_level else None
    json_mode = (
        json_logs
        or is_simple_output()
        or os.getenv("INDEXED_LOG_JSON", "false").lower() == "true"
    )
    effective_level = (level or "WARNING").upper()
    bootstrap_logging(
        level=effective_level,
        debug=(effective_level == "DEBUG"),
        quiet=(effective_level == "ERROR"),
        rich_console=_log_console,
        theme_styles=THEME_STYLES,
        log_dir=Path.home() / ".indexed" / "logs",
        json_mode=json_mode,
    )

    # Store resolved mode_override on ctx.obj for subcommands to access
    ctx.obj["mode_override"] = "local" if local else None
    # Store the raw (normalized) engine selector, mirroring mode_override: None
    # when unset. ``isinstance`` guards the direct-call path in tests where the
    # unpassed option is still its typer OptionInfo default, not a str/None.
    if isinstance(engine, str):
        from .composition import normalize_engine_selector

        ctx.obj["engine"] = normalize_engine_selector(engine)
    else:
        ctx.obj["engine"] = None

    from indexed.config import get_config

    from .composition import register_app_config

    register_app_config(get_config(mode_override=ctx.obj.get("mode_override")))

    if local:
        from indexed.config import ensure_storage_dirs, get_local_root

        workspace = Path.cwd()
        local_root = get_local_root(workspace)
        ensure_storage_dirs(local_root, is_local=True)


from ._app_setup import register_commands  # noqa: E402

# Wire every subcommand onto the app at import time so the console-script entry
# points (`indexed.cli.app:app` / `:main`) get a fully-populated CLI.
register_commands(app)


__all__ = [
    "app",
    "main",
    "svc_create",  # noqa: F822
    "svc_update",  # noqa: F822
    "svc_clear",  # noqa: F822
    "svc_search",  # noqa: F822
    "svc_status",  # noqa: F822
    "SourceConfig",  # noqa: F822
]


def __getattr__(name: str):
    """Lazy load heavy dependencies for tests."""
    if name == "svc_create":
        from indexed.core.engine import create

        return create
    elif name == "svc_update":
        from indexed.core.engine import update

        return update
    elif name == "svc_clear":
        from indexed.core.engine import clear

        return clear
    elif name == "svc_search":
        from indexed.core.engine import search

        return search
    elif name == "svc_status":
        from indexed.core.engine import status

        return status
    elif name == "SourceConfig":
        from indexed.core.engine import SourceConfig

        return SourceConfig
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


def main() -> None:
    """CLI entry point."""
    from .usage_errors import run_cli

    # Wire logging BEFORE Typer parses args so any third-party module imported
    # during command resolution can't leak to stderr. The Typer callback
    # reconfigures with the resolved verbosity (idempotent).
    bootstrap_logging(
        level="WARNING",
        rich_console=_log_console,
        theme_styles=THEME_STYLES,
    )

    try:
        run_cli(app)
    except IndexedError as exc:
        from indexed.config.errors import ConfigValidationError

        from .errors import exit_code_for, format_cli_error
        from .utils.simple_output import is_simple_output

        # Debug retains the full cause chain; the default surface shows only
        # the single actionable diagnostic below.
        if get_current_log_level() == "DEBUG":
            from loguru import logger as _logger

            _logger.opt(exception=exc).debug("Command failed")

        # No `escape()` here: `print_error` renders through a `rich.text.Text`
        # sink, which is literal by construction (never markup-parsed), so a
        # user-supplied `[core.v2.rerank].enabled` prints verbatim. Escaping
        # first would leak the backslash into the output.
        if isinstance(exc, ConfigValidationError) and is_simple_output():
            print_error(str(exc))
        else:
            print_error(format_cli_error(exc))
        sys.exit(exit_code_for(exc))


if __name__ == "__main__":
    main()
