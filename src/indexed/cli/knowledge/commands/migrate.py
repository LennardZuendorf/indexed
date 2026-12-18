"""Migrate command: convert a v1 collection to the v2 engine (core-v2/4, R7).

Thin command — parse options, resolve storage, delegate to the facade-exposed
``migrate`` service, render the result. It imports ONLY ``indexed.core.engine``
(the version-dispatching facade) for engine work (above-facade rule); the actual
migration lives in ``indexed.core.v2.migration``. Heavy/core imports stay lazy
(``__getattr__``) so CLI startup stays <1s.
"""

from pathlib import Path
from shlex import join
from typing import Annotated, Optional

import typer

from ...utils.console import console
from ...utils.components import (
    print_error,
    print_info,
    print_success,
    print_warning,
)
from ...utils.components.info_row import print_fact_rows
from ...utils.components.theme import locator_heading
from ...utils.logging import is_verbose_mode
from ...utils.simple_output import is_simple_output, print_json
from ...utils.storage_info import (
    display_storage_mode_for_command,
    report_selection_notices,
)

app = typer.Typer(help="Migrate a v1 collection to the v2 engine")


@app.command()
def migrate(
    ctx: typer.Context,
    collection: Optional[str] = typer.Argument(
        None, help="Collection name to migrate to v2"
    ),
    collection_opt: Annotated[
        Optional[str],
        typer.Option(
            "--collection",
            "-c",
            help="Collection name to migrate (alias for the positional argument).",
        ),
    ] = None,
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview the saved snapshot, target model and retained backup",
    ),
    from_source: bool = typer.Option(
        False,
        "--from-source",
        help="Re-read a files source when the recorded scope can be verified",
    ),
    purge_backup: bool = typer.Option(
        False,
        "--purge-backup",
        help="Separately remove the verified backup of a completed migration",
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
    """Convert a v1 collection to the v2 engine (offline by default).

    Builds the v2 collection aside, validates it (counts + a probe search), then
    swaps it in — keeping the original as ``<name>.v1-backup`` (rollback-safe).
    ``--dry-run`` previews the saved snapshot without writing files.
    ``--from-source`` requires a verifiable files source scope.
    Run ``--purge-backup`` separately after reviewing the retained backup.

    Examples:
        indexed index migrate my-docs --dry-run   # preview only
        indexed index migrate my-docs             # migrate, keep backup
        indexed index migrate my-docs --purge-backup
    """
    if collection_opt is not None:
        if collection and collection != collection_opt:
            print_error(
                "Pass the collection once — as a positional OR --collection, not both."
            )
            raise typer.Exit(1)
        collection = collection_opt

    if not collection:
        print_error(
            "Missing collection name — pass it as a positional argument or with --collection/-c."
        )
        raise typer.Exit(1)

    if (dry_run and from_source) or (purge_backup and (dry_run or from_source)):
        message = "Use --dry-run, --from-source and --purge-backup separately."
        if is_simple_output():
            print_json({"status": "error", "collection": collection, "error": message})
        else:
            print_error(message)
        raise typer.Exit(1)

    # Module-level lazy service (supports monkeypatching in tests).
    from . import migrate as this_module
    from indexed.cli.composition import (
        make_manifest_factory,
        resolve_collections_context,
    )

    setup_root_logger_svc = this_module.setup_root_logger

    mode_override = ctx.obj.get("mode_override") if ctx.obj else None
    # A store command resolves its definition permissively: an entry the store
    # cannot serve yet is a bootstrap step, not a refusal (#344 follow-up).
    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=False
    )
    collections_path = str(cli_ctx.collections_path)

    effective_level = log_level or ("INFO" if verbose else None)
    setup_root_logger_svc(level_str=effective_level, json_mode=json_logs)
    report_selection_notices(cli_ctx)

    simple = is_simple_output()
    if not is_verbose_mode() and not simple:
        display_storage_mode_for_command(console, strict_selection=False)

    # --from-source rebuilds the connector via the manifest (the from_manifest
    # seam update uses); the offline default needs no connector wiring.
    manifest_factory = make_manifest_factory(cli_ctx) if from_source else None

    try:
        result = this_module.svc_migrate(
            collection,
            collections_path=collections_path,
            dry_run=dry_run,
            from_source=from_source,
            purge_backup=purge_backup,
            manifest_factory=manifest_factory,
        )
    except Exception as e:
        if simple:
            print_json({"status": "error", "collection": collection, "error": str(e)})
            raise typer.Exit(1)
        print_error(f"Failed to migrate '{collection}'")
        print_fact_rows(console, [("Reason", str(e))])
        raise typer.Exit(1)

    _render_result(result, simple, Path(collections_path), purge_backup)


def _render_result(
    result, simple: bool, collections_path: Path, purge_requested: bool
) -> None:
    """Render a MigrationResult as ``--simple-output`` JSON or a human report."""
    if simple:
        print_json(
            {
                "status": result.action,
                "collection": result.name,
                "dry_run": result.dry_run,
                "from_source": result.from_source,
                "documents": result.number_of_documents,
                "chunks": result.number_of_chunks,
                "embedding_model": result.embedding_model,
                "vector_store": result.vector_store,
                "backup_path": result.backup_path,
                "backup_purged": result.backup_purged,
                "validated": result.validated,
            }
        )
        return

    backup = result.backup_path or str(collections_path / f"{result.name}.v1-backup")
    if result.action == "purge-backup":
        console.print(locator_heading("v1 backup cleanup", result.name, target=console))
        print_fact_rows(console, [("Backup", backup)])
        if result.backup_purged:
            print_success(f"Removed the v1 backup for '{result.name}'")
        else:
            print_warning(
                "The v1 backup remains. Inspect the retained data before cleanup."
            )
        return

    heading = "Migration preview" if result.dry_run else "Migration complete"
    disposition = "Planned (v1 to v2)" if result.dry_run else "Migrated (v1 to v2)"
    console.print(locator_heading(heading, result.name, target=console))
    rows = [
        ("Source", "live source" if result.from_source else "v1 stored content"),
        ("Destination", str(collections_path / result.name)),
        ("Disposition", disposition),
        ("Documents", str(result.number_of_documents)),
        ("Chunks", str(result.number_of_chunks)),
        ("Embedding model", result.embedding_model),
        ("Vector store", result.vector_store),
    ]
    if result.validated:
        rows.append(("Validation", "Passed"))
    if result.dry_run:
        if not purge_requested:
            rows.append(("Planned backup", backup))
    elif result.backup_purged:
        rows.append(("Backup", f"Removed ({backup})"))
    elif result.backup_path or purge_requested:
        rows.append(("Backup", backup))
        rows.append(("Rollback", "Restore the v1 collection from this backup."))
        rows.append(
            (
                "Remove backup",
                join(
                    ["indexed", "index", "migrate", "--purge-backup", "--", result.name]
                ),
            )
        )
    print_fact_rows(console, rows)
    if result.dry_run:
        print_info("Dry run: no files were changed. Re-run without --dry-run.")
    elif purge_requested and not result.backup_purged:
        print_warning(
            "The v1 backup remains. Inspect the retained data before cleanup."
        )


def __getattr__(name: str):
    """Lazy load heavy dependencies for tests and performance.

    The service resolves through the version-dispatching facade
    (``indexed.core.engine.migrate``) under a DISTINCT name (``svc_migrate``) so
    it doesn't collide with this module's ``migrate`` Typer command; tests
    monkeypatch ``migrate.svc_migrate``.
    """
    if name == "svc_migrate":
        from indexed.core.engine import migrate

        return migrate
    elif name == "setup_root_logger":
        from ...utils.logging import setup_root_logger

        return setup_root_logger
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
