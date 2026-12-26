"""``index watch`` — keep one collection fresh while the command runs.

Opt-in by construction: nothing starts this loop except typing the command, it
runs in the foreground, and it dies with the process. Only ``localFiles``
collections can be watched — the other connectors have no local source tree.
"""

from typing import Annotated, Optional

import typer
from loguru import logger

from ...utils.components import print_error
from ...utils.console import console, render_user_text
from ...utils.components.info_row import print_fact_rows
from ...utils.components.theme import locator_heading
from ...utils.simple_output import is_simple_output
from indexed.core.result_identity import strip_control
from ... import output
from ...collection_report import watch_pass, watched
from ...watch_config import resolve_watch_config

app = typer.Typer(help="Watch a collection and update it as its files change")


@app.command()
def watch(
    ctx: typer.Context,
    collection: Optional[str] = typer.Argument(
        None, help="Collection to watch (must read from a local directory)"
    ),
    collection_opt: Annotated[
        Optional[str],
        typer.Option(
            "--collection",
            "-c",
            help="Collection to watch (alias for the positional argument).",
        ),
    ] = None,
    debounce: Annotated[
        Optional[float],
        typer.Option(
            "--debounce",
            "-d",
            help=(
                "Seconds of quiet after the last change before one update runs. "
                "Default: watch.debounce_seconds (5.0 for managed code, otherwise 2.0)."
            ),
        ),
    ] = None,
    poll_interval: Annotated[
        Optional[float],
        typer.Option(
            "--poll-interval",
            help=(
                "Seconds between scans of the source tree. "
                "Default: watch.poll_interval_seconds (2.0)."
            ),
        ),
    ] = None,
    once: bool = typer.Option(
        False,
        "--once",
        help="Run a single update pass and exit instead of watching.",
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
):
    """Keep a collection fresh: poll its source tree, one update per change burst.

    Runs in the foreground until Ctrl-C — no background daemon is started. If the
    watched source path disappears (unmounted, renamed, deleted) the loop logs an
    error and keeps the last good index instead of running an update that would
    empty the collection; it resumes when the path returns.
    """
    for name, value in (("--debounce", debounce), ("--poll-interval", poll_interval)):
        if value is not None and not value > 0:
            message = f"{name} must be greater than zero"
            output.refuse("usage_error", message, exit_code=2)

    collection = output.one_collection(collection, collection_opt)
    if not collection:
        from ...wizards import pick_collection

        collection = pick_collection(ctx, "Watch which collection?", local_only=True)
    if not collection:
        output.refuse(
            "missing_argument",
            "Missing collection name",
            "--collection",
            printed="Name the collection to watch: indexed index watch <collection>",
        )

    output.require_collection_name(collection)
    output.data().setdefault("collections", [])

    from ...composition import resolve_collections_context, wiring_kwargs_for_update
    from ...utils.logging import setup_root_logger
    from indexed.core.engine import (
        SourceConfig,
        require_live_source,
        status as svc_status,
    )
    from indexed.core.errors import CoreError
    from indexed.core.engine import update as run_update
    from . import watch_service
    from .update_service import _read_manifest_reader_config

    setup_root_logger(
        level_str=log_level or ("INFO" if verbose else None), json_mode=json_logs
    )

    mode_override = ctx.obj.get("mode_override") if ctx.obj else None
    # A store command resolves its definition permissively: an entry the store
    # cannot serve yet is a bootstrap step, not a refusal (#344 follow-up).
    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=False
    )
    collections_path = str(cli_ctx.collections_path)
    output.set_store(cli_ctx)
    config_service = cli_ctx.config_service
    from ...utils.storage_info import report_selection_notices

    report_selection_notices(cli_ctx)
    engine_flag = ctx.obj.get("engine") if ctx.obj else None

    settings = resolve_watch_config(config_service)
    debounce_seconds = (
        debounce if debounce is not None else float(settings.debounce_seconds)
    )
    poll_seconds = (
        poll_interval
        if poll_interval is not None
        else float(settings.poll_interval_seconds)
    )

    statuses = svc_status([collection], collections_path=collections_path)
    if not statuses:
        output.refuse(
            "collection_not_found",
            f"Collection '{collection}' not found",
            "indexed index inspect",
        )
    coll_status = statuses[0]
    from indexed.config.checkout_generations import is_managed, reads_foreign
    from pathlib import Path
    import time

    directory = Path(collections_path) / collection
    if is_managed(directory):
        from indexed.config.errors import ConfigurationError

        if reads_foreign(cli_ctx.workspace, directory):
            message = (
                f"Collection '{collection}' was built by another repository; "
                "watch it there."
            )
            output.refuse(
                "collection_unavailable",
                message,
                "indexed index inspect",
                exit_code=2,
            )

        def selected() -> bool:
            fresh = resolve_collections_context(
                workspace=cli_ctx.workspace,
                mode_override=mode_override,
                strict_selection=False,
            )
            return (
                fresh.selection is not None
                and collection in fresh.selection
                and fresh.collections_path == cli_ctx.collections_path
            )

        if not selected():
            output.refuse(
                "config_invalid",
                "Select this managed collection in indexed.toml before watching it.",
                exit_code=2,
            )
        wiring = wiring_kwargs_for_update(cli_ctx)
        if engine_flag is not None:
            wiring["engine"] = engine_flag
        quiet = debounce if debounce is not None else settings.managed_debounce_seconds
        try:
            watcher = watch_service.checkout_watch(
                cli_ctx.workspace, directory, quiet, wiring, selected
            )
            watcher.publish = watched(
                watcher.publish,
                collection,
                collections_path,
                stream=not once,
                workspace=cli_ctx.workspace,
            )
            if once:
                watcher.step(once=True)
                console.print("Update pass finished.")
                return
            console.print(
                f"Watching {collection} (debounce {quiet:g}s, poll {poll_seconds:g}s) — Ctrl-C to stop."
            )
            while selected():
                watcher.step()
                time.sleep(poll_seconds)
        except KeyboardInterrupt:
            console.print("Stopped watching.")
            # The one pass never finished, so the envelope must not read as ok.
            if once and output.active():
                raise typer.Exit(130) from None
        except (ConfigurationError, CoreError) as exc:
            if output.active():
                output.fail_exception(exc, exit_code=2)
            print_error(str(exc))
            raise typer.Exit(2) from exc
        return
    try:
        require_live_source(collection, collections_path=collections_path)
    except CoreError as exc:
        if output.active():
            output.fail_exception(exc, exit_code=1)
        print_error(str(exc))
        raise typer.Exit(1) from exc
    source_type = getattr(coll_status, "source_type", None) or "localFiles"
    if source_type != "localFiles":
        output.refuse(
            "usage_error",
            f"Collection '{collection}' is not a localFiles collection.",
            printed=f"Collection '{collection}' reads from {source_type}, not a local "
            "source tree — only localFiles collections can be watched.",
            exit_code=2,
        )

    target = watch_service.resolve_watch_target(
        collection, collections_path, config_service=config_service
    )
    if target is None:
        reader_cfg = _read_manifest_reader_config(collection, collections_path)
        base_path = str(reader_cfg.get("basePath") or "")
        output.error("source_failed", "Source path is not a directory.")
        print_error(f"Cannot watch '{collection}'")
        print_fact_rows(
            console,
            [
                ("Source", base_path or "<unset>"),
                (
                    "Reason",
                    "Source path is not a directory. Restore it before watching.",
                ),
            ],
        )
        raise typer.Exit(2)
    base_path = target.base_path

    if not coll_status.indexers:
        print_error(f"Collection '{collection}' has no indexers configured")
        raise typer.Exit(1)
    source_config = SourceConfig(
        name=collection,
        type=source_type,
        base_url_or_path="",
        indexer=coll_status.indexers[0],
    )
    update_wiring = wiring_kwargs_for_update(cli_ctx)
    if engine_flag is not None:
        update_wiring["engine"] = engine_flag

    def scan() -> "watch_service.WatchSignature | None":
        return target.scan()

    #: Failed passes in a row, and the last reason, for a watch that gives up.
    failed: list[str] = []

    def apply_update() -> None:
        # Clean overlay per pass, mirroring run_update_loop (R3): the manifest
        # factory re-applies this collection's stored settings via from_manifest.
        config_service.clear_overlay()
        with watch_pass(collection, collections_path, stream=not once):
            try:
                run_update([source_config], **update_wiring)
            except Exception as exc:
                if output.active():
                    failed.append(output.classify(exc)[1])
                raise
        failed.clear()

    if once:
        if scan() is None:
            output.error("source_failed", "Source path is not readable")
            print_error(f"Cannot watch '{collection}'")
            print_fact_rows(
                console,
                [("Source", str(base_path)), ("Reason", "Source path is not readable")],
            )
            raise typer.Exit(2)
        apply_update()
        console.print("Update pass finished.")
        return

    simple = is_simple_output()
    if simple:
        console.print(
            f"Watching {base_path} for '{collection}' "
            f"(debounce {debounce_seconds:g}s, poll {poll_seconds:g}s) — Ctrl-C to stop."
        )
    else:
        console.print(locator_heading("Watching", collection, target=console))
        print_fact_rows(console, [("Source", str(base_path))])
        console.print(
            f"  Debounce {debounce_seconds:g}s, poll {poll_seconds:g}s. Ctrl-C to stop."
        )

    def report_progress(message: str) -> None:
        if simple:
            console.print(message)
        else:
            console.print(
                render_user_text(f"  {strip_control(message)}", target=console),
                soft_wrap=True,
            )
        logger.info(message)

    try:
        exit_code = watch_service.run_watch_loop(
            scan=scan,
            apply_update=apply_update,
            debounce_seconds=debounce_seconds,
            poll_interval_seconds=poll_seconds,
            log_info=report_progress,
            log_error=logger.error,
        )
    except KeyboardInterrupt:
        console.print("Stopped watching.")
        return
    console.print("Stopped watching.")
    if exit_code != 0:
        output.error(
            "source_failed",
            f"{len(failed)} update passes failed: {failed[-1]}"
            if failed
            else "The watched source path is not readable.",
        )
        raise typer.Exit(exit_code)
