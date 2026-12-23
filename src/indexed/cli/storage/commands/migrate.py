"""``indexed storage migrate`` — move local collections into the shared store.

Thin command: parse options, resolve the workspace, delegate to the migration
service, render the report. It imports no engine internals — the service talks
to the facade.
"""

from pathlib import Path
from typing import Optional

import typer

from ...utils.console import console, render_user_text
from ...utils.components import (
    print_error,
    print_info,
    print_success,
    print_warning,
)
from ...utils.components.info_row import print_fact_rows
from ...utils.components.theme import locator_heading
from ...utils.logging import setup_root_logger
from ...utils.simple_output import is_simple_output, print_json

app = typer.Typer(help="Move local collections into the shared global store")


@app.command()
def migrate(
    ctx: typer.Context,
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Report what would move, including collisions; change nothing",
    ),
    rollback: bool = typer.Option(
        False,
        "--rollback",
        help="Undo this workspace's migration and restore its local collections",
    ),
    on_collision: str = typer.Option(
        "abort",
        "--on-collision",
        help="What to do when the shared store already has a collection with the "
        "same name: abort (default), adopt (identical copy), or rename",
    ),
    verify: Optional[str] = typer.Option(
        None,
        "--verify",
        help="How to decide two collections are identical: structural (default: "
        "manifest + file names and sizes, fast, does NOT compare content) or hash "
        "(streamed SHA-256 of every file; reads the whole index, refuses on any "
        "mismatch). With --on-collision adopt, hash never deletes a local copy "
        "unless its content matches. No effect with --rollback",
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Enable verbose (INFO) logging"
    ),
    log_level: Optional[str] = typer.Option(
        None, "--log-level", help="Set logging level (DEBUG, INFO, WARNING, ERROR)"
    ),
):
    """Share one index between projects instead of copying it.

    ``migrate`` moves this project's collections into ``~/.indexed`` under a
    stable id and records that id in a committed ``indexed.toml`` at the Git
    worktree root, so a second clone or project selects the same data instead of
    building a copy. ``--dry-run`` reports collisions and affected data; an
    interrupted run resumes where it stopped; ``--rollback`` puts everything
    back. ``--verify`` defaults to ``structural`` (file names and sizes, not
    content); pass ``--verify hash`` to compare every byte before anything is
    deleted.

    Examples:
        indexed storage migrate --dry-run
        indexed storage migrate
        indexed storage migrate --verify hash
        indexed storage migrate --rollback
    """
    from . import _migration as service

    if dry_run and rollback:
        print_error("Pass either --dry-run or --rollback, not both.")
        raise typer.Exit(1)

    setup_root_logger(level_str=log_level or ("INFO" if verbose else None))
    simple = is_simple_output()
    workspace = Path.cwd()

    try:
        if rollback:
            report = service.rollback(workspace)
        else:
            report = service.migrate(
                workspace, dry_run=dry_run, on_collision=on_collision, verify=verify
            )
    except Exception as exc:  # typed StorageError subclasses carry the remedy
        if simple:
            print_json({"status": "error", "error": str(exc)})
            raise typer.Exit(1)
        print_error("Shared-store migration failed")
        print_fact_rows(console, [("Reason", str(exc))])
        raise typer.Exit(1)

    if simple:
        print_json(report.to_dict())
        return
    _render(report)


def _render(report) -> None:
    """Render a MigrationReport as a human report."""
    if report.action == "noop":
        print_info("Nothing to migrate: this workspace has no local collections.")
        return
    if report.action == "plan":
        heading = "Shared store preview"
    elif report.action == "rollback":
        heading = "Rolled back the shared-store migration"
    else:
        heading = "Moved collections into the shared store"
    console.print(locator_heading(heading, target=console))

    for item in report.collections:
        console.print()
        console.print(render_user_text(item.name, "bold"), soft_wrap=True)
        if report.action == "rollback":
            source, destination = item.target, item.source
            disposition = (
                "Restore local copy"
                if item.action == "adopt"
                else "Restore local collection"
            )
        else:
            source, destination = item.source, item.target
            disposition = item.action.capitalize()

        rows = [
            ("Source", source),
            ("Destination", destination),
            ("Disposition", disposition),
            ("Engine", f"v{item.engine}"),
            ("Data", f"{item.size_bytes / 1024:.1f} KiB"),
        ]
        if item.collision:
            rows.append(("Collision", item.collision))
        print_fact_rows(console, rows)

    console.print()
    for message in report.messages:
        print_info(message)
    if report.collisions:
        print_warning(
            f"{report.collisions} collision(s). Nothing was changed. Re-run with "
            "--on-collision adopt (byte-identical copy) or rename."
        )
        return
    if report.action == "plan":
        print_info(
            f"Dry run: {len(report.collections)} collection(s), "
            f"{report.affected_bytes / 1024:.1f} KiB would move. Nothing changed."
        )
        return
    if report.resumed:
        print_info("Resumed an interrupted migration; no data was duplicated.")
    if report.action == "migrate":
        print_success(
            f"{len(report.collections)} collection(s) now live in the shared store"
        )
        print_fact_rows(
            console,
            [
                ("Store", report.global_collections),
                ("Rollback", "indexed storage migrate --rollback"),
            ],
        )
    else:
        print_success(f"{len(report.collections)} collection(s) restored")
        print_fact_rows(console, [("Store", report.local_collections)])
