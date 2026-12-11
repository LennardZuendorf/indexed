"""Storage mode information display utilities.

This module provides utilities to display which storage mode (global/local)
is being used for the current command.
"""

from __future__ import annotations

import logging
import shlex
from pathlib import Path
from typing import Literal, Optional, cast

from rich.console import Console

from .components.theme import (
    get_dim_style,
)
from .console import can_encode, render_user_text

logger = logging.getLogger(__name__)


StorageMode = Literal["global", "local"]


def get_context_value(key: str) -> object | None:
    """Read a value from the active Typer/Click context.

    Typer >=0.26 vendors Click, so ``click.get_current_context()`` returns
    ``None`` inside a Typer command. Try the vendored context first.
    """
    for module, attr in (
        ("typer._click.globals", "get_current_context"),
        ("click", "get_current_context"),
    ):
        try:
            import importlib

            get_current_context = getattr(importlib.import_module(module), attr)
            ctx = get_current_context(silent=True)
        except Exception:
            logger.debug("Could not read context via %s", module, exc_info=True)
            continue
        if ctx is not None and ctx.obj:
            return ctx.obj.get(key)
    return None


def inspect_command(collection: str, collections_path: str) -> str:
    """Build the inspect command for the store resolved by this operation."""
    from indexed.config import get_collections_path, get_local_root

    local_path = get_collections_path(get_local_root()).resolve()
    options = ["--local"] if Path(collections_path).resolve() == local_path else []
    separator = ["--"] if collection.startswith("-") else []
    return shlex.join(["indexed", *options, "index", "inspect", *separator, collection])


def get_context_mode_override() -> Optional[StorageMode]:
    """Read a valid ``mode_override`` from the active Typer/Click context."""
    override = get_context_value("mode_override")
    if override in ("global", "local"):
        return cast(StorageMode, override)
    return None


def get_storage_indicator(
    mode: StorageMode,
    path: Path,
    reason: Optional[str] = None,
    *,
    include_icon: bool = True,
) -> str:
    """
    Constructs a formatted indicator showing the storage mode, the storage root path (with the home directory replaced by `~`), and an optional reason.

    Parameters:
        mode (StorageMode): "global" or "local".
        path (Path): Path to the storage root.
        reason (Optional[str]): Optional explanation for using this mode.

    Returns:
        str: A single formatted string containing an icon, the capitalized mode label, the path, and the optional reason (e.g. "🌐 Global storage (~/.indexed) - via config setting").
    """
    mode_display = mode.capitalize()
    path_display = str(path)
    try:
        relative_path = path.resolve().relative_to(Path.home().resolve())
    except (OSError, RuntimeError, ValueError):
        pass
    else:
        path_display = str(Path("~") / relative_path)
    indicator = f"{mode_display} storage ({path_display})"
    if include_icon:
        icon = "🌐" if mode == "global" else "📁"
        indicator = f"{icon} {indicator}"
    return f"{indicator} - {reason}" if reason else indicator


def print_storage_info(
    console: Console,
    mode: StorageMode,
    path: Path,
    reason: Optional[str] = None,
    *,
    newline_before: bool = False,
    newline_after: bool = True,
) -> None:
    """
    Prints a formatted storage mode indicator to the given Rich Console.

    Parameters:
        console (Console): Rich Console to print to.
        mode (StorageMode): Storage mode label, either "global" or "local".
        path (Path): Path to the storage root; home directory may be shown as "~".
        reason (Optional[str]): Optional explanatory text appended to the indicator.
        newline_before (bool): If True, print a blank line before the indicator.
        newline_after (bool): If True, print a blank line after the indicator.
    """
    if newline_before:
        console.print()

    target = console if isinstance(getattr(console, "encoding", None), str) else None
    include_icon = target is None or can_encode(
        target, "🌐" if mode == "global" else "📁"
    )
    indicator = get_storage_indicator(mode, path, reason, include_icon=include_icon)
    console.print(render_user_text(indicator, style=get_dim_style(), target=target))

    if newline_after:
        console.print()


def get_storage_mode_and_reason(
    has_local: bool,
    mode_override: Optional[StorageMode],
    config_mode: Optional[StorageMode],
    workspace_pref: Optional[StorageMode],
) -> tuple[StorageMode, str]:
    """
    Resolve which storage mode to use and provide a short reason explaining the choice.

    Resolution precedence (highest to lowest): CLI override, config setting, workspace preference, presence of a local .indexed folder, then default to global.

    Parameters:
        has_local (bool): True if a local .indexed directory exists in the workspace.
        mode_override (Optional[StorageMode]): Mode explicitly specified via CLI flags.
        config_mode (Optional[StorageMode]): Mode from the project's config (e.g., config.toml).
        workspace_pref (Optional[StorageMode]): Previously saved workspace preference.

    Returns:
        tuple[StorageMode, str]: Chosen storage mode and a concise reason (e.g., "via --local flag", "via config setting", "saved preference", "local .indexed found", or "default").
    """
    if mode_override == "local":
        return ("local", "via --local flag")

    if config_mode == "local":
        return ("local", "via config setting")
    if config_mode == "global":
        return ("global", "via config setting")

    if workspace_pref == "local":
        return ("local", "saved preference")
    if workspace_pref == "global":
        return ("global", "saved preference")

    if has_local:
        return ("local", "local .indexed found")

    return ("global", "default")


def report_selection_notices(
    cli_ctx: object, *, include_unresolved: bool = True
) -> None:
    """Report the resolver's notices, including entries the store cannot serve.

    ``CliContext`` carries these as DATA (the resolver can run more than once per
    command, and ``indexed lsp`` must never write to stdout), so the command that
    owns the output stream prints them — plain text on stderr under
    ``--simple-output``, where stdout is a parseable envelope.

    A store command resolves its definition permissively: an entry whose
    collection does not exist yet is a bootstrap step, not a refusal. Printing
    the reason is what keeps that tolerance from being silent — the command must
    never present a scope narrower than the committed file as if it were whole.
    """
    notices: list[str] = list(getattr(cli_ctx, "warnings", ()))
    if include_unresolved:
        selection = getattr(cli_ctx, "selection", None)
        notices.extend(
            str(entry.reason) for entry in getattr(selection, "unresolved", ())
        )
    if not notices:
        return

    from .simple_output import is_simple_output

    if is_simple_output():
        import typer

        for notice in notices:
            typer.echo(notice, err=True)
        return

    from .components import print_warning

    for notice in notices:
        print_warning(notice)


def display_storage_mode_for_command(
    console: Console, *, strict_selection: bool = True
) -> None:
    """
    Display the storage mode indicator for the current command.

    This should be called by commands after they initialize ConfigService.
    It determines the storage mode based on ConfigService state and displays
    a brief indicator to the user.

    ``strict_selection`` is relaxed by the commands that act *on* the store they
    resolve — ``index create``/``update``/``remove``/``watch``/``migrate``/
    ``inspect`` — and by ``index search``, whose payload reports a vanished
    selected collection per source instead of aborting (#340). A definition
    naming a collection the store does not hold yet is the state those commands
    exist to change, so refusing them is the deadlock this option removes
    (#344 follow-up). ``init`` and the language server keep the fail-closed
    default, and a malformed file fails everywhere.

    Parameters:
        console (Console): Rich Console to print to.
        strict_selection (bool): Fail on an entry the store cannot serve (default).
    """
    from indexed.config import has_local_config, get_local_root, get_global_root

    from indexed.cli.composition import resolve_collections_context

    mode_override = get_context_mode_override()

    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=strict_selection
    )
    config_service = cli_ctx.config_service
    workspace = Path.cwd()
    local_exists = has_local_config(workspace)

    storage_path = (
        get_local_root(workspace) if cli_ctx.mode == "local" else get_global_root()
    )

    config_mode = None
    try:
        config_data = config_service.load_raw()
        config_mode = config_data.get("storage", {}).get("mode")
    except Exception:
        logger.debug("Failed to read config mode from store", exc_info=True)

    workspace_pref = config_service.get_workspace_preference()

    mode, reason = get_storage_mode_and_reason(
        has_local=local_exists,
        mode_override=mode_override,
        config_mode=config_mode if config_mode in ("local", "global") else None,
        workspace_pref=workspace_pref,
    )

    print_storage_info(
        console=console,
        mode=mode,
        path=storage_path,
        reason=reason,
        newline_before=False,
        newline_after=True,
    )
