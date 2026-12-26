"""``indexed config validate`` — validate the active configuration."""

from typing import Optional

import typer

# Import get_config at module level so tests can patch it.
from indexed.config import get_config
from indexed.cli import output
from indexed.cli.utils.console import console
from indexed.cli.utils.components import print_error, print_success
from indexed.cli.utils.components.info_row import print_fact_rows
from indexed.cli.utils.components.theme import locator_heading

from ._helpers import setup_command_logging


def validate(
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Enable verbose (INFO) logging",
        rich_help_panel="Logging",
    ),
    json_logs: bool = typer.Option(
        False,
        "--json-logs",
        help="Output logs as JSON (structured)",
        rich_help_panel="Logging",
    ),
    log_level: Optional[str] = typer.Option(
        None,
        "--log-level",
        help="Set logging level (DEBUG, INFO, WARNING, ERROR)",
        rich_help_panel="Logging",
    ),
) -> None:
    """
    Validate the active configuration against registered validation rules.

    Exits with status code 1 on any error.
    """
    setup_command_logging(verbose, json_logs, log_level)

    config = get_config()
    errs = config.validate(field_errors=True)

    if output.active():
        from . import _envelope

        _envelope.validation(errs, config)
        if errs:
            raise typer.Exit(1)
        return

    console.print(locator_heading("Configuration Validation", target=console))
    if not errs:
        print_success("All configuration values are valid")
        return

    error_count = len(errs)
    plural = "error" if error_count == 1 else "errors"
    print_error(f"{error_count} validation {plural} found")
    print_fact_rows(console, errs)
    if any("url" in path for path, _ in errs):
        console.print("  Suggestion: Use format https://company.atlassian.net")
    raise typer.Exit(1)
