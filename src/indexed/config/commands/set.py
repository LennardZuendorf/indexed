"""``indexed config set`` — set a configuration value at a dot-path."""

from typing import Any, Optional

import typer
from loguru import logger

# Import get_config at module level so tests can patch it.
from indexed.config import get_config
from indexed.cli import output
from indexed.protocols.cli_output import ErrorCode
from indexed.config.trust import CONNECTOR_ROUTES, REMOTE_SECTIONS
from indexed.cli.utils.console import console, render_user_text
from indexed.cli.utils.components import (
    get_secondary_style,
    print_success,
    print_error,
    print_warning,
)

from indexed.cli.utils.components.info_row import print_fact_rows
from indexed.cli.utils.components.theme import locator_heading

from . import _envelope
from ._helpers import (
    setup_command_logging,
    _coerce_value,
    _is_sensitive_key,
    _masked_config_value,
)


def set_config(
    ctx: typer.Context,
    key: Optional[str] = typer.Argument(
        None, help="Dot path (e.g., core.v2.ranking.mode)"
    ),
    value: Optional[str] = typer.Argument(None, help="Value (auto-coerced)"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview change without saving"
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
    """Set a configuration value at dot-path in workspace config."""
    setup_command_logging(verbose, json_logs, log_level)

    config = get_config()
    if key is None or value is None:
        from indexed.cli.wizards import ask_setting

        key, value = ask_setting(ctx, config, key, value)
    coerced = _coerce_value(value)

    if key == "core.engine":
        # R3: validate/normalize through the exact same normalizer the
        # engine-selector resolution path (--engine/env) uses, so all three
        # surfaces report a byte-identical clean message on a bad value
        # instead of a raw multi-line pydantic dump. Runs BEFORE --dry-run
        # (issue #186) so a preview of an invalid value is rejected too.
        from indexed.cli import composition
        from indexed.config.errors import ConfigurationError

        try:
            coerced = composition.normalize_engine_selector(str(value))
        except ConfigurationError as exc:
            output.error("config_invalid", str(exc), "indexed config set")
            console.print()
            print_error(str(exc))
            raise typer.Exit(1)

    if key.startswith("core.v2.") and _is_sensitive_key(key):
        console.print()
        output.refuse(
            "config_invalid",
            "Keys for embedding providers and vector stores are not config. Set "
            "OPENAI_API_KEY or the INDEXED_* key of the backend (see the README) "
            "in the environment or ~/.indexed/.env.",
        )

    if key in ("core", "core.v2", *CONNECTOR_ROUTES) or key.startswith(REMOTE_SECTIONS):
        # Before the preview too, so a rejected value is never echoed.
        reason = config.rejection(key, coerced)
        if reason:
            console.print()
            output.refuse("config_invalid", reason, "indexed config validate")

    # Get old value if exists
    try:
        old_raw = config.load_raw() or {}
        from indexed.config.path_utils import get_by_path

        old_value = get_by_path(old_raw, key, default=None)
    except Exception:
        old_value = None

    rows = [
        ("Key", key),
        ("Previous", _masked_config_value(key, old_value)),
    ]
    if dry_run:
        _envelope.change(key, old_value, coerced, applied=False, path=None)
        console.print(locator_heading("Configuration Preview", target=console))
        print_fact_rows(
            console, [*rows, ("Proposed", _masked_config_value(key, coerced))]
        )
        console.print(
            render_user_text(
                "  Preview only - not saved (remove --dry-run to save)",
                get_secondary_style(),
            )
        )
        return

    is_secret = _is_sensitive_key(key)
    # Secrets are written to .env as-typed (no type coercion, e.g. a purely
    # numeric token must not silently become an int).
    write_value = value if is_secret else coerced

    field_info: dict[str, Any] = {"sensitive": is_secret}
    if is_secret:
        # Resolve the connector-declared .env key (e.g. "sources.jira.api_token"
        # -> "ATLASSIAN_TOKEN") so the secret lands where the connector reads
        # it, instead of a fallback derived from the last dot-path segment.
        resolved_env_var = config.resolve_sensitive_env_var(key)
        if resolved_env_var:
            field_info["env_var"] = resolved_env_var
        else:
            fallback_env_var = key.split(".")[-1].upper()
            logger.warning(
                "No registered connector field for '{}'; saving to .env key "
                "'{}', which may not be what the connector reads",
                key,
                fallback_env_var,
            )
            console.print()
            print_warning(
                f"No connector mapping found for '{key}' — saved under "
                f"'.env' key '{fallback_env_var}' (best-effort fallback)"
            )

    try:
        config.set_value(key, write_value, field_info=field_info)

        errs = config.validate(field_errors=True)
        written = str(
            config.env_path() if is_secret else config.store.resolved_config_path()
        )
        _envelope.change(key, old_value, write_value, applied=True, path=written)
        if errs:
            for path, message in errs if output.active() else ():
                output.warn("validation", output.clean_external(f"{path}: {message}"))
            print_warning("Validation warnings detected")
            print_fact_rows(console, errs)

        console.print(locator_heading("Configuration Updated", target=console))
        print_fact_rows(
            console, [*rows, ("Applied", _masked_config_value(key, write_value))]
        )
        if is_secret:
            print_success("Secret saved to .env (kept out of config.toml)")
        else:
            # F4: name the actual resolved destination (global or workspace
            # config.toml) instead of a hardcoded literal.
            print_success("Configuration saved")
            target_path = config.store.resolved_config_path()
            print_fact_rows(console, [("Location", str(target_path))])

    except Exception as e:
        code: ErrorCode = (
            "storage_error" if isinstance(e, OSError) else "config_invalid"
        )
        output.error(code, output.clean_external(str(e)))
        console.print()
        print_error(f"Error: {e}")
        raise typer.Exit(1)
