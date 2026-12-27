"""``indexed config get`` — read a single configuration value."""

from typing import Any, Optional

import typer

# Aliased at module level (the command below is itself named ``get_config``) so
# tests can patch this seam without shadowing the Typer command.
from indexed.config import get_config as _resolve_config
from indexed.cli.utils.console import console
from indexed.cli.utils.components import print_info
from indexed.cli.utils.components.info_row import print_fact_rows
from indexed.cli.utils.components.theme import locator_heading

from ._helpers import (
    setup_command_logging,
    _is_sensitive_key,
    _mask_sensitive_raw,
    _masked_config_value,
    _describe_value_origin,
)


def get_config(
    ctx: typer.Context,
    key: Optional[str] = typer.Argument(
        None, help="Dot path (e.g., core.v2.ranking.mode)"
    ),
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
    """Get a single configuration value from the resolved (merged) config.

    Sensitive values (tokens, passwords) are masked and never echoed in
    cleartext (C1).
    """
    setup_command_logging(verbose, json_logs, log_level)

    config = _resolve_config()
    if key is None:
        from indexed.cli.wizards import ask_key

        key = ask_key(ctx, config)
    from indexed.config.path_utils import get_by_path

    raw = config.load_raw() or {}
    value = get_by_path(raw, key, default=None)
    is_default = False
    if key == "core.engine":
        from indexed.core.facade_config import DEFAULT_ENGINE, normalize_engine_selector

        is_default = value is None
        value = (
            DEFAULT_ENGINE
            if is_default
            else normalize_engine_selector(value, persisted=True)
        )

    from indexed.cli import output
    from indexed.cli.utils.simple_output import is_simple_output, print_json

    if output.active():
        from . import _envelope

        _envelope.value(key, value, config, is_default=is_default)
        return

    if is_simple_output():
        # Never dump secrets in cleartext (C1). A dict value (the key is a
        # section/ancestor path like ``sources.jira``) is masked RECURSIVELY so
        # nested secret leaves (e.g. ``api_token``) are hidden; a sensitive leaf
        # value is masked directly. Non-secrets keep their real typed value so
        # scripts still get it.
        out: Any
        if isinstance(value, dict):
            out = _mask_sensitive_raw(value, key)
        elif value is not None and _is_sensitive_key(key):
            out = "*****"
        else:
            out = value
        print_json({key: out})
        return

    if value is None:
        console.print()
        print_info(f"Key not found: {key}")
        console.print()
        return

    display_value = _masked_config_value(key, value)
    if is_default:
        display_value = f"{display_value} (default)"
    origin = (
        "Default" if is_default else _describe_value_origin(key, config.value_layers())
    )
    console.print(locator_heading("Configuration Value", target=console))
    print_fact_rows(
        console, [("Key", key), ("Value", display_value), ("Origin", origin)]
    )
