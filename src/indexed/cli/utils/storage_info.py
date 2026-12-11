"""Storage mode information display utilities.

This module provides utilities to display which storage mode (global/local)
is being used for the current command.
"""

from __future__ import annotations

import logging
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Optional, cast

from rich.console import Console
from rich.text import Text

from .components.theme import (
    get_dim_style,
    graphics_style,
)
from .console import can_encode, console, render_user_text
from .simple_output import is_simple_output

if TYPE_CHECKING:
    from indexed.config.workspace_selection import WorkspaceSelection
    from indexed.cli.composition import CliContext

logger = logging.getLogger(__name__)


StorageMode = Literal["global", "local"]

_CREATE_HELP = "indexed index create --help"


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
    indicator = f"{mode.capitalize()} storage ({_storage_path_display(path)})"
    if include_icon:
        icon = "🌐" if mode == "global" else "📁"
        indicator = f"{icon} {indicator}"
    return f"{indicator} - {reason}" if reason else indicator


def _storage_path_display(path: Path) -> str:
    try:
        relative = path.resolve().relative_to(Path.home().resolve())
    except (OSError, RuntimeError, ValueError):
        return str(path)
    return str(Path("~") / relative)


def _print_context_fact(
    output: Console,
    label: str,
    value: str,
    *,
    marker: tuple[str, str] | None = None,
    wrap: bool = True,
) -> None:
    prefix = Text()
    if marker:
        prefix.append(*marker)
        prefix.append(" ")
    else:
        prefix.append("  ")
    prefix.append(label, style=get_dim_style())
    prefix.pad_right(13 - prefix.cell_len)
    target = output if isinstance(getattr(output, "encoding", None), str) else None
    text = render_user_text(value, target=target)
    if not wrap:
        output.print(prefix + text, soft_wrap=True)
        return
    continuation = Text(" " * prefix.cell_len)
    width = max(1, output.width - prefix.cell_len)
    for index, line in enumerate(text.wrap(output, width, overflow="fold")):
        output.print((prefix if index == 0 else continuation) + line, soft_wrap=True)


def print_workspace_summary(
    output: Console,
    selection: WorkspaceSelection | None,
    *,
    suggest_create: bool = False,
) -> None:
    """Render the workspace and unresolved entries, with Inspect's next steps on request."""
    entries = selection.unresolved if selection else ()
    if selection:
        _print_context_fact(output, "Workspace", selection.path.name)
    if entries:
        names = ", ".join(
            f"{entry.name} (unknown ID)" if entry.unknown_id else entry.name
            for entry in entries
        )
        _print_context_fact(output, "Missing", names, marker=("!", "yellow"))
    next_steps = []
    if selection and any(entry.unknown_id for entry in entries):
        next_steps.append(
            f"Replace unknown collection IDs with names in {selection.path.name}."
        )
    if suggest_create and (
        not entries or any(not entry.unknown_id for entry in entries)
    ):
        next_steps.append(_CREATE_HELP)
    if next_steps:
        output.print()
        _print_next(output, "\n".join(next_steps))


def _print_next(output: Console, value: str) -> None:
    arrow = "›" if can_encode(output, "›") else ">"
    _print_context_fact(output, "Next", value, marker=(arrow, graphics_style(output)))


def print_create_help(output: Console) -> None:
    """Offer the actual create command when there is no collection to use."""
    _print_next(output, _CREATE_HELP)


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

    if is_simple_output():
        target = (
            console if isinstance(getattr(console, "encoding", None), str) else None
        )
        include_icon = target is None or can_encode(
            target, "🌐" if mode == "global" else "📁"
        )
        indicator = get_storage_indicator(mode, path, reason, include_icon=include_icon)
        console.print(render_user_text(indicator, style=get_dim_style(), target=target))
    else:
        indicator = f"{mode.capitalize()} ({_storage_path_display(path)})"
        if reason and reason != "default":
            indicator = f"{indicator} - {reason}"
        _print_context_fact(console, "Storage", indicator, wrap=False)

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
    cli_ctx: object, *, include_unresolved: bool = True, detailed: bool = False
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
    from .logging import is_verbose_mode

    selection = getattr(cli_ctx, "selection", None) if include_unresolved else None
    entries = getattr(selection, "unresolved", ())
    notices: list[str] = list(getattr(cli_ctx, "warnings", ()))
    simple = is_simple_output()
    detailed = detailed or is_verbose_mode()
    if simple or detailed:
        notices.extend(str(entry.reason) for entry in entries)
    if simple:
        import typer

        for notice in notices:
            typer.echo(notice, err=True)
        return

    from .components import print_warning

    for notice in notices:
        print_warning(notice)
    if entries and not detailed:
        print_workspace_summary(console, selection)


def display_storage_mode_for_command(
    console: Console,
    *,
    strict_selection: bool = True,
    newline_after: bool = True,
    mode_override: Optional[StorageMode] = None,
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
    from indexed.cli.composition import resolve_collections_context

    mode_override = mode_override or get_context_mode_override()

    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=strict_selection
    )
    print_resolved_storage_mode(
        console, cli_ctx, mode_override=mode_override, newline_after=newline_after
    )


def print_resolved_storage_mode(
    console: Console,
    cli_ctx: CliContext,
    *,
    mode_override: Optional[StorageMode] = None,
    newline_after: bool = True,
) -> None:
    """Display the storage context already resolved by a command."""
    from indexed.config import has_local_config, get_local_root, get_global_root

    if getattr(cli_ctx, "selection", None) is not None and not is_simple_output():
        print_storage_info(
            console, "global", get_global_root(), newline_after=newline_after
        )
        return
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
        newline_after=newline_after,
    )
