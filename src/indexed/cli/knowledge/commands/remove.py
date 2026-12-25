"""Remove command for removing collections."""

from pathlib import Path
from typing import Annotated, Callable, Optional

import typer
from rich.markup import escape

from ... import output
from ...utils import prompts
from ...utils.console import console
from ...utils.components.info_row import print_fact_rows
from ...utils.components.theme import locator_heading
from ...utils.components import (
    get_dim_style,
    print_success,
    print_error,
    print_warning,
)
from ...utils.format import format_size, format_time, format_source_type
from ...utils.simple_output import is_simple_output, print_json
from ...utils.logging import is_verbose_mode
from ...utils.progress_bar import create_phased_progress, build_progress_title
from ...utils.context_managers import NoOpContext
from ...utils.storage_info import (
    display_storage_mode_for_command,
    print_create_help,
    report_selection_notices,
)

app = typer.Typer(help="Remove collections")


def _confirm_removal(path: Path) -> None:
    print_fact_rows(
        console,
        [
            ("Target", str(path)),
            ("Effect", "Delete the stored index. Source files are kept."),
        ],
    )
    if not prompts.can_prompt():
        prompts.refuse(
            "Removing needs confirmation; pass --force to remove.",
            "confirmation_required",
            hint="--force",
        )
    if not prompts.confirm("Continue?"):
        console.print(f"[{get_dim_style()}]Cancelled[/{get_dim_style()}]")
        raise typer.Exit(0)


def _remove_corrupt_collection(
    collection: str,
    collections_path: str,
    simple: bool,
    force: bool,
    clear_svc: Callable[..., None],
) -> None:
    """Remove a collection that exists on disk but is unreadable/corrupt.

    ``inspect()`` OMITS collections whose manifest can't be parsed (foundation/6
    E1), so the normal name lookup above never finds them — but the directory
    still occupies disk space, and a user must still be able to remove/recover
    it (foundation/6 regression fix). There is no valid metadata to show here,
    so this path skips the detail card and goes straight to confirm-then-delete.
    """
    if simple:
        try:
            clear_svc([collection], collections_path=collections_path)
            print_json(
                {
                    "status": "removed",
                    "collection": collection,
                    "note": "collection was corrupt/unreadable",
                }
            )
        except Exception as e:
            print_json({"status": "error", "collection": collection, "error": str(e)})
            raise typer.Exit(1)
        return

    print_warning(f"Collection '{collection}' is present but corrupt/unreadable")

    if not force:
        _confirm_removal(Path(collections_path) / collection)

    try:
        clear_svc([collection], collections_path=collections_path)
        console.print()
        print_success(f"Collection '{collection}' removed")
    except Exception as e:
        print_error(f"Failed to remove '{collection}': {e}")
        raise typer.Exit(1)


@app.command()
def remove(
    ctx: typer.Context,
    collection: Optional[str] = typer.Argument(None, help="Collection name to remove"),
    collection_opt: Annotated[
        Optional[str],
        typer.Option(
            "--collection",
            "-c",
            help="Collection name to remove (alias for the positional argument).",
        ),
    ] = None,
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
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
    """Remove a collection from the index.

    Examples:
        indexed remove my-collection      # Remove with confirmation
        indexed remove my-collection -f   # Remove without confirmation
    """
    collection = output.one_collection(collection, collection_opt)

    if not collection:
        from ...wizards import pick_collection

        collection = pick_collection(
            ctx, "Remove which collection?", include_unreadable=True
        )
        # --force vouches for a typed name, not for a pick from a list.
        force = force and collection is None

    if not collection:
        output.refuse(
            "missing_argument",
            "Missing collection name",
            "--collection",
            printed="Missing collection name — pass it as a positional argument "
            "or with --collection/-c.",
        )

    output.require_collection_name(collection)

    # Use module-level lazy-loaded services (supports mocking in tests)
    from . import remove as this_module
    from indexed.cli.composition import resolve_collections_context

    clear_svc = this_module.clear
    inspect_svc = this_module.inspect
    collection_exists_svc = this_module.collection_exists
    setup_root_logger_svc = this_module.setup_root_logger

    mode_override = ctx.obj.get("mode_override") if ctx.obj else None
    # A store command resolves its definition permissively: an entry the store
    # cannot serve yet is a bootstrap step, not a refusal (#344 follow-up).
    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=False
    )
    collections_path = str(cli_ctx.collections_path)
    output.set_store(cli_ctx)

    # Pass an explicit --engine through so a retired selector is refused (R2).
    engine_flag = ctx.obj.get("engine") if ctx.obj else None
    engine_kwargs = {"engine": engine_flag} if engine_flag is not None else {}

    # Setup logging based on options
    effective_level = log_level or ("INFO" if verbose else None)
    setup_root_logger_svc(level_str=effective_level, json_mode=json_logs)
    report_selection_notices(cli_ctx)

    simple = is_simple_output()

    # Display storage mode indicator (not in verbose/simple mode, to keep logs clean)
    if not is_verbose_mode() and not simple:
        display_storage_mode_for_command(console, strict_selection=False)

    # Fetch all collections to validate
    all_collections = inspect_svc(collections_path=collections_path)

    # Find the target collection
    target_collection = None
    for coll in all_collections:
        if coll.name == collection:
            target_collection = coll
            break

    if output.active():
        from ...collection_report import remove_collection

        remove_collection(
            collection,
            collections_path,
            target_collection,
            exists=collection_exists_svc,
            force=force,
            clear=clear_svc,
            engine_kwargs=engine_kwargs,
        )
        return

    if target_collection is None:
        # inspect() OMITS collections whose manifest can't be read (foundation/6
        # E1) — but a directory that still exists on disk, corrupt or not,
        # must remain removable. Fall back to a raw existence check before
        # reporting "not found" (foundation/6 regression fix).
        if collection_exists_svc(collection, collections_path=collections_path):
            _remove_corrupt_collection(
                collection, collections_path, simple, force, clear_svc
            )
            return

        if not all_collections:
            console.print(
                f"\n[{get_dim_style()}]No collections found[/{get_dim_style()}]"
            )
            if simple:
                console.print(
                    f"[{get_dim_style()}]Get started: indexed index create [source][/{get_dim_style()}]"
                )
            else:
                print_create_help(console)
            return

        print_error(f"Collection '{collection}' not found")
        console.print(
            f"\n[{get_dim_style()}]Available collections:[/{get_dim_style()}]"
        )
        for coll in all_collections:
            console.print(f"  • {escape(coll.name)}")
        console.print()
        raise typer.Exit(1)

    # Simple output mode: skip confirmation, output JSON
    if simple:
        try:
            clear_svc([collection], collections_path=collections_path, **engine_kwargs)
            print_json({"status": "removed", "collection": collection})
        except Exception as e:
            print_json({"status": "error", "collection": collection, "error": str(e)})
            raise typer.Exit(1)
        return

    console.print(locator_heading("Remove collection", collection, target=console))

    rows = []
    if target_collection.source_type:
        rows.append(("Type", target_collection.source_type))
    rows.append(("Documents", str(target_collection.number_of_documents)))
    rows.append(("Chunks", str(target_collection.number_of_chunks)))
    if target_collection.disk_size_bytes:
        rows.append(("Size", format_size(target_collection.disk_size_bytes)))
    if target_collection.updated_time:
        rows.append(("Updated", format_time(target_collection.updated_time)))

    print_fact_rows(console, rows)

    # Show confirmation dialog
    if not force:
        path = target_collection.relative_path or str(
            Path(collections_path) / collection
        )
        _confirm_removal(Path(path).absolute())

    # Execute removal
    try:
        if is_verbose_mode():
            # Verbose mode: show all logs, no progress UI
            with NoOpContext():
                clear_svc(
                    [collection], collections_path=collections_path, **engine_kwargs
                )
        else:
            # Normal mode: phased progress display
            source_type = target_collection.source_type
            source_display = format_source_type(source_type) if source_type else ""
            title = build_progress_title("Removing", collection, source_display)

            with create_phased_progress(title=title) as phased:
                phased.start_phase("Removing collection data")
                clear_svc(
                    [collection], collections_path=collections_path, **engine_kwargs
                )
                phased.finish_phase("Removing collection data")

        console.print()
        print_success(f"Collection '{collection}' removed")

    except Exception as e:
        print_error(f"Failed to remove '{collection}': {e}")
        raise typer.Exit(1)


def __getattr__(name: str):
    """Lazy load heavy dependencies for tests and performance."""
    if name == "clear":
        from indexed.core.engine import clear

        return clear
    elif name == "inspect":
        from indexed.core.engine import inspect

        return inspect
    elif name == "collection_exists":
        from indexed.core.engine import collection_exists

        return collection_exists
    elif name == "setup_root_logger":
        from ...utils.logging import setup_root_logger

        return setup_root_logger
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
