"""Update command for refreshing collections."""

from typing import Annotated, Any, Optional

import typer

from indexed.config import ConfigService
from ... import output
from ...utils.logging import is_verbose_mode
from ...utils.simple_output import is_simple_output, print_json
from ...utils.context_managers import NoOpContext
from ...utils.components.summary import create_summary
from ...utils.console import console
from ...utils.progress_bar import create_phased_progress
from ...utils.components import print_error, print_info
from ...utils.credentials import ensure_credentials_for_source
from ...utils.format import format_source_type as _format_source_type

# Public/test surface: the Typer app + command, plus the helpers the test suite
# imports directly. ``_format_source_type`` is re-exported here (the renderer
# that used it now lives in update_service) — listing it keeps that intentional.
__all__ = [
    "app",
    "update",
    "_config_existed_before",
    "_get_config_path",
    "_format_update_comparison",
    "_format_source_type",
]

app = typer.Typer(help="Update collections")


def _config_existed_before(config_service: ConfigService) -> bool:
    """
    Determine whether a configuration file existed prior to an operation based on the ConfigService's resolved storage mode.

    Returns:
        bool: `True` if a local config file exists when storage mode is "local", or `True` if a global config file exists when storage mode is not "local"; `False` otherwise.
    """
    storage_mode = config_service.resolve_storage_mode()
    if storage_mode == "local":
        return config_service.store.has_local_config()
    else:
        return config_service.store.has_global_config()


def _get_config_path(config_service: ConfigService) -> str:
    """
    Return the path to the active configuration file based on the resolved storage mode.

    Parameters:
        config_service (ConfigService): Service used to determine storage mode and access configured paths.

    Returns:
        str: The configuration file path — the workspace path when storage mode is "local", otherwise the global path.
    """
    storage_mode = config_service.resolve_storage_mode()
    if storage_mode == "local":
        return str(config_service.store.workspace_path)
    else:
        return str(config_service.store.global_path)


def _format_update_comparison(before, after):
    """Render the before/after comparison card.

    Thin wrapper over ``update_service.format_update_comparison`` that injects
    *this* module's ``console`` so unit tests patching ``update.console`` (and
    the loop's own patched console) still capture the print. The rendering impl
    moved to update_service (thin command, fat service — mirrors search_render).
    """
    from . import update_service as svc

    svc.format_update_comparison(before, after, console=console)


@app.command()
def update(
    ctx: typer.Context,
    collection: Optional[str] = typer.Argument(
        None,
        help="Collection name to update (omit for those indexed.toml selects, "
        "or all without one)",
    ),
    collection_opt: Annotated[
        Optional[str],
        typer.Option(
            "--collection",
            "-c",
            help="Collection name to update (alias for the positional argument).",
        ),
    ] = None,
    allow_deletions: bool = typer.Option(
        False,
        "--allow-deletions",
        help=(
            "Apply deletions that the safety guard refuses, such as an emptied "
            "source. Each one is still confirmed with the source."
        ),
    ),
    all_collections: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Update every collection in the store, ignoring indexed.toml.",
        ),
    ] = False,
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
):
    """Refresh and re-index a collection or all collections."""
    collection = output.one_collection(collection, collection_opt)
    # Lifting the guard is a decision about one source, never about all of them.
    if allow_deletions and collection is None:
        output.refuse(
            "usage_error",
            "--allow-deletions needs the name of one collection.",
            "--allow-deletions",
        )

    if all_collections and collection is not None:
        message = "Pass a collection name or --all, not both."
        output.error("usage_error", message, "--all")
        if is_simple_output() and not output.active():
            print_json({"status": "error", "error": message})
        else:
            print_error(message)
        raise typer.Exit(1)
    output.require_collection_name(collection)

    # Use module-level lazy-loaded services (supports mocking in tests). The
    # loop/aggregation live in update_service; it reaches these same seams back
    # through ``this_module`` so tests keep patching one place (foundation E8).
    from . import update as this_module
    from . import update_service as svc

    setup_root_logger_svc = this_module.setup_root_logger

    from ...composition import wiring_kwargs_for_update
    from indexed.cli.composition import resolve_collections_context

    mode_override = ctx.obj.get("mode_override") if ctx.obj else None
    # A store command resolves its definition permissively: an entry the store
    # cannot serve yet is a bootstrap step, not a refusal (#344 follow-up).
    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=False
    )
    update_wiring = wiring_kwargs_for_update(cli_ctx)
    # Keep supporting explicit v2 assertions in existing scripts.
    engine_flag = ctx.obj.get("engine") if ctx.obj else None
    if engine_flag is not None:
        update_wiring["engine"] = engine_flag
    if allow_deletions:
        update_wiring["allow_deletions"] = True
    collections_path = str(cli_ctx.collections_path)
    output.set_store(cli_ctx)
    config_service = cli_ctx.config_service

    # Setup logging based on options
    effective_level = log_level or ("INFO" if verbose else None)
    setup_root_logger_svc(level_str=effective_level, json_mode=json_logs)

    # Check if config existed before
    config_existed = _config_existed_before(config_service)

    simple = is_simple_output()

    # Display storage mode indicator (not in verbose/simple mode, to keep logs clean)
    if not is_verbose_mode() and not simple:
        from ...utils.storage_info import display_storage_mode_for_command

        display_storage_mode_for_command(console, strict_selection=False)

    # An entry the store cannot serve yet is reported, then the update runs:
    # `update` cannot create a collection, but refusing it helps nobody.
    from ...utils.storage_info import report_selection_notices

    scope = None
    if collection is None and not all_collections and cli_ctx.selection is not None:
        scope = svc.UpdateScope.from_selection(cli_ctx.selection)

    # A scoped update names the missing entries itself.
    report_selection_notices(cli_ctx, include_unresolved=scope is None)

    # Resolve collections + capture before-state (thin command: parse + delegate)
    read_only: list[str] = []
    collections_to_update = svc.resolve_collections_to_update(
        this_module,
        collection=collection,
        collections_path=collections_path,
        simple=simple,
        scope=scope,
        read_only=read_only,
    )
    if collections_to_update is None:
        return

    before_data = svc.capture_before_state(
        this_module,
        collections=collections_to_update,
        collections_path=collections_path,
        simple=simple,
    )

    # Fat service: attempt every collection, collecting per-collection failures.
    # The command owns the progress/credential seams (kept importable here so
    # the UI-parity source scan still sees create_phased_progress in update.py)
    # and hands them to the loop; reading them here preserves test patching.
    outcome = svc.run_update_loop(
        this_module,
        collections=collections_to_update,
        before_data=before_data,
        update_wiring=update_wiring,
        collections_path=collections_path,
        config_service=config_service,
        simple=simple,
        noop_context=NoOpContext,
        create_phased_progress=create_phased_progress,
        ensure_credentials=ensure_credentials_for_source,
    )

    # Notify user if config was newly created during the updates
    if not config_existed and _config_existed_before(config_service) and not simple:
        console.print()
        print_info(
            f"Created new config file with default settings: "
            f"{_get_config_path(config_service)}"
        )

    # Simple output mode: JSON status
    if simple:
        svc.aggregate_simple_outcome(
            this_module, outcome, before_data, collections_path
        )
        payload: dict[str, Any] = {
            "status": "error" if outcome.failed_collections else "updated",
            "collections": outcome.updated_collections,
            "total_documents": outcome.total_docs,
            "total_chunks": outcome.total_chunks,
        }
        if outcome.failed_collections:
            payload["failed_collections"] = outcome.failed_collections
        # What a scoped run did not touch.
        outside: dict[str, Any] = {}
        if scope and scope.missing:
            outside["missing_collections"] = scope.missing
        if scope and scope.left_alone:
            outside["left_alone"] = scope.left_alone
        if read_only:
            outside["read_only"] = read_only
        if output.active():
            output.data().setdefault("collections", [])
            output.data().update(outside)
        else:
            print_json(payload | outside)
        if outcome.failed_collections:
            raise typer.Exit(1)
        return

    # Result summary for multiple collections (not shown in verbose mode — logs cover it)
    if len(collections_to_update) > 1 and not is_verbose_mode():
        summary = create_summary(
            "Result",
            svc.build_result_summary_text(len(collections_to_update), outcome),
        )
        console.print(summary)
        console.print()

    # A per-collection failure must still exit non-zero even though every
    # collection was attempted (foundation/6 E8).
    if outcome.failed_collections:
        names = ", ".join(f"'{n}'" for n in outcome.failed_collections)
        print_error(f"Failed to update: {names}")
        raise typer.Exit(1)


def __getattr__(name: str):
    """Lazy load heavy dependencies for tests and performance.

    The engine ops resolve through the version-dispatching facade
    (``indexed.core.engine``), NOT ``core.v1.engine`` directly — so an explicit
    ``--engine`` injected into ``update_wiring`` reaches per-collection detection
    (the facade ``update``/``status``/``inspect`` accept ``engine=``; v1's did
    not, which crashed ``update --engine`` with a ``TypeError``).
    """
    if name == "update_service":
        from indexed.core.engine import update

        return update
    elif name == "SourceConfig":
        from indexed.core.engine import SourceConfig

        return SourceConfig
    elif name == "svc_status":
        from indexed.core.engine import status

        return status
    elif name == "inspect":
        from indexed.core.engine import inspect

        return inspect
    elif name == "setup_root_logger":
        from ...utils.logging import setup_root_logger

        return setup_root_logger
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
