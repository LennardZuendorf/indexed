"""Orchestration service for the update command (thin command, fat service).

``update.py`` parses args and renders; the multi-collection work lives here:
resolving which collections to refresh, capturing before-state, running the
per-collection update loop, and collecting per-collection failures.

Foundation E8 is the load-bearing behavior: the loop attempts *every*
collection even when one fails, collects the failures, and lets the command
exit non-zero — a single bad collection can't abort the rest or masquerade as
a silent success.

The loop reaches its rendering + service seams through the ``cmd`` module
handle (the ``update`` command module) rather than importing them directly, so
the command module stays the single place tests patch (``console``,
``print_error``, ``update_service``, ``inspect``, …) and the lazy service
loaders resolve exactly as they do for the command itself.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Any, NoReturn

import typer
from rich.markup import escape
from rich.text import Text

from indexed.core.errors import CoreError, UnsafeDeletionError
from ... import output
from ...collection_report import CollectionReport
from ...utils.prompts import CANCEL_EXIT_CODE
from ...utils.simple_output import print_json
from ...utils.components.theme import (
    get_heading_style,
    get_dim_style,
    get_success_style,
    get_error_style,
    locator_heading,
)
from ...utils.components import print_success
from ...utils.console import console, render_user_text
from ...utils.storage_info import inspect_command, print_create_help
from ...utils.format import format_source_type


def _read_manifest_reader_config(collection_name: str, collections_path: str) -> dict:
    """Read the reader dict from a collection manifest; return {} on failure."""
    try:
        import json
        from pathlib import Path

        from indexed.utils.publish_lock import reading

        manifest_path = Path(collections_path) / collection_name / "manifest.json"
        with reading(manifest_path.parent):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        return manifest.get("reader", {})
    except Exception:
        pass
    return {}


def _display_collection_update_header(
    coll_name: str,
    source_type: str | None,
    reader_config: dict,
    *,
    console: Any = console,
) -> None:
    """Print the per-collection heading block before progress bars.

    ``console`` is injected by ``run_update_loop`` (as ``cmd.console``) so tests
    patching ``update.console`` capture the header prints too; it defaults to the
    shared console for direct use.
    """
    from indexed.core.source_metadata import source_metadata
    from ...utils.components.info_row import create_info_row
    from ...utils.files_source_display import build_excluded_row_text
    from indexed.connectors.files.schema import DEFAULT_EXCLUDED_DIRS

    console.print()
    console.print(locator_heading(f'Updating Collection "{coll_name}"'))

    if source_type:
        console.print(create_info_row("Type", format_source_type(source_type)))

    target = console if isinstance(getattr(console, "encoding", None), str) else None
    source = source_metadata(reader_config)
    if source["source_url"]:
        console.print(
            create_info_row(
                "URL", render_user_text(source["source_url"], target=target).plain
            ),
            soft_wrap=True,
        )
    if source["source_query"]:
        console.print(
            create_info_row(
                "Query", render_user_text(source["source_query"], target=target).plain
            ),
            soft_wrap=True,
        )

    if source_type == "localFiles" and reader_config:
        path = str(reader_config.get("basePath", ""))
        console.print(
            create_info_row("Path", render_user_text(path, target=target).plain),
            soft_wrap=True,
        )

        include_patterns: list[str] = reader_config.get("includePatterns") or ["*"]
        positive = [p for p in include_patterns if not p.startswith("!")]
        # Manifests written before the schema fix (rendering-fixes/2, Part A)
        # persisted fnmatch.translate("*") instead of the literal "*" for the
        # default pattern; recognize that known translation too so already-
        # persisted collections display correctly without a create/update cycle.
        is_default = positive == ["*"] or positive == [fnmatch.translate("*")]
        patterns_display = "* (all files)" if is_default else ", ".join(positive)
        # Label kept inside `get_info_row_label_width()` (10) so it pads and
        # aligns like the Type/Path/Excluded rows around it (R3) — the former
        # "Included Patterns" (17) overran the budget and jammed the value
        # straight onto the label with no separating space.
        console.print(
            create_info_row("Included", render_user_text(patterns_display).plain)
        )

        _dirs = reader_config.get("excludedDirs")
        excluded_dirs: list[str] = (
            _dirs if isinstance(_dirs, list) else list(DEFAULT_EXCLUDED_DIRS)
        )
        respect_gitignore: bool = reader_config.get("respectGitignore", True)
        console.print(
            create_info_row(
                "Excluded",
                render_user_text(
                    build_excluded_row_text(
                        path, include_patterns, excluded_dirs, respect_gitignore
                    )
                ).plain,
            )
        )

    console.print()


def format_update_comparison(
    before: Any, after: Any, *, console: Any = console
) -> None:
    """Print the measured before/after counts and timestamps."""
    from ...utils.components.info_row import create_info_row

    def format_change(before_val, after_val) -> "str | Text":
        """Style the change in measured values before adding it to the row."""
        if before_val is None or after_val is None:
            return f"{before_val} -> {after_val}"

        success = get_success_style()
        error = get_error_style()
        dim = get_dim_style()
        delta = after_val - before_val
        if delta > 0:
            return Text.from_markup(
                f"{before_val} -> {after_val} ([{success}]+{delta}[/{success}])"
            )
        elif delta < 0:
            return Text.from_markup(
                f"{before_val} -> {after_val} ([{error}]{delta}[/{error}])"
            )
        else:
            return Text.from_markup(
                f"{before_val} -> {after_val} [{dim}](no change)[/{dim}]"
            )

    def format_size_change(before_bytes, after_bytes) -> "str | Text":
        """Format size change with proper units (see format_change docstring)."""
        from indexed.cli.utils.format import format_size

        if before_bytes is None or after_bytes is None:
            return f"{before_bytes} -> {after_bytes}"

        before_str = format_size(before_bytes)
        after_str = format_size(after_bytes)
        success = get_success_style()
        error = get_error_style()
        dim = get_dim_style()
        delta = after_bytes - before_bytes
        if delta > 0:
            return Text.from_markup(
                f"{before_str} -> {after_str} ([{success}]+{format_size(delta)}[/{success}])"
            )
        elif delta < 0:
            return Text.from_markup(
                f"{before_str} -> {after_str} ([{error}]{format_size(abs(delta))}[/{error}])"
            )
        else:
            return Text.from_markup(
                f"{before_str} -> {after_str} [{dim}](no change)[/{dim}]"
            )

    rows: list[tuple[str, str | Text]] = []

    # Documents count
    if hasattr(before, "number_of_documents") and hasattr(after, "number_of_documents"):
        before_docs = getattr(before, "number_of_documents", 0)
        after_docs = getattr(after, "number_of_documents", 0)
        rows.append(("Documents", format_change(before_docs, after_docs)))

    # Chunks count
    if hasattr(before, "number_of_chunks") and hasattr(after, "number_of_chunks"):
        before_chunks = getattr(before, "number_of_chunks", 0)
        after_chunks = getattr(after, "number_of_chunks", 0)
        rows.append(("Chunks", format_change(before_chunks, after_chunks)))

    # Size change
    if hasattr(before, "disk_size_bytes") and hasattr(after, "disk_size_bytes"):
        before_size = getattr(before, "disk_size_bytes", None)
        after_size = getattr(after, "disk_size_bytes", None)
        rows.append(("Size", format_size_change(before_size, after_size)))

    # Updated time (human-readable)
    if hasattr(after, "updated_time") and after.updated_time:
        from indexed.cli.utils.format import format_time

        readable_time = format_time(after.updated_time)
        rows.append(("Updated", readable_time))

    for name, value in rows:
        detail = value if isinstance(value, Text) else render_user_text(value)
        console.print(create_info_row(name, "") + detail)


@dataclass
class UpdateOutcome:
    """Aggregated result of a multi-collection update run."""

    successfully_updated: list[str] = field(default_factory=list)
    failed_collections: list[str] = field(default_factory=list)
    updated_collections: list[dict] = field(default_factory=list)
    total_docs: int = 0
    total_chunks: int = 0
    docs_delta: int = 0
    chunks_delta: int = 0


@dataclass
class UpdateScope:
    """What a bare update in a repository covers (#476 R11)."""

    #: Every name the definition selects, built or not.
    names: tuple[str, ...]
    #: Why an unknown collection id cannot be built by ``init``.
    unknown_ids: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    left_alone: int = 0

    @classmethod
    def from_selection(cls, selection: Any) -> "UpdateScope":
        return cls(
            names=selection.scope,
            unknown_ids={
                e.name: e.reason for e in selection.unresolved if e.unknown_id
            },
        )


def _apply_scope(
    cmd: Any, scope: UpdateScope, stored: list[str], *, simple: bool
) -> list[str]:
    """Narrow ``stored`` to the scope and report what falls outside either side."""
    selected = [name for name in stored if name in scope.names]
    scope.missing = [name for name in scope.names if name not in stored]
    scope.left_alone = len(stored) - len(selected)

    for name in scope.missing:
        message = scope.unknown_ids.get(name) or (
            f"Collection '{name}' is not built yet. Run `indexed init`, here or in "
            "the repository that declares it."
        )
        if simple:
            typer.echo(message, err=True)
        else:
            cmd.console.print(render_user_text(message), soft_wrap=True)
    if scope.left_alone and not simple:
        noun = "collection" if scope.left_alone == 1 else "collections"
        cmd.console.print(
            f"[{get_dim_style()}]{scope.left_alone} other {noun} left alone "
            f"(--all updates the whole store)[/{get_dim_style()}]",
            soft_wrap=True,
        )
    return selected


def _foreign(names: list[str], collections_path: str) -> list[str]:
    """The names this repository may only read, so must not update."""
    from pathlib import Path

    from indexed.config.checkout_generations import reads_foreign
    from indexed.config.errors import ConfigurationError

    found = []
    for name in names:
        try:
            if reads_foreign(None, Path(collections_path) / name):
                found.append(name)
        except ConfigurationError, OSError:
            pass  # The update itself reports what is wrong.
    return found


def _read_only_message(name: str) -> str:
    return (
        f"Collection '{name}' was built by another repository and is read-only "
        f"here. Run `indexed index update {name}` in that repository."
    )


def _report_read_only(cmd: Any, name: str, *, simple: bool) -> None:
    output.warn("read_only", _read_only_message(name))
    if simple:
        typer.echo(_read_only_message(name), err=True)
    else:
        message = render_user_text(_read_only_message(name))
        cmd.console.print(message, soft_wrap=True)


def _stop(cmd: Any, message: str, *, simple: bool) -> NoReturn:
    """End the update as text: a JSON error object, or a printed one."""
    if simple:
        print_json({"status": "error", "error": message})
    else:
        cmd.print_error(message)
    raise typer.Exit(1)


def resolve_collections_to_update(
    cmd: Any,
    *,
    collection: str | None,
    collections_path: str,
    simple: bool,
    scope: UpdateScope | None = None,
    read_only: list[str] | None = None,
) -> list[str] | None:
    """Resolve which collections to update.

    Returns the list of collection names, or ``None`` when there is nothing to
    do (the "no collections" message was already emitted — the command should
    return cleanly). Raises ``typer.Exit(1)`` when a *named* collection does not
    exist.

    Legacy collections stay visible so bulk and named updates can report
    the upgrade requirement. ``scope`` narrows a bulk update and may leave it
    empty; it is filtered here because ``status([])`` means the whole store.
    Another repository's checkout collections are reported into ``read_only``
    and skipped; naming one raises ``typer.Exit(1)``.
    """
    if collection is None:
        all_statuses = cmd.svc_status(collections_path=collections_path)
        if not all_statuses and scope is None:
            if output.active():
                output.set_data({"collections": []})
                output.warn("no_collections", "No collections found")
                return None
            if simple:
                print_json({"error": "No collections found"})
                return None
            cmd.console.print(
                f"\n[{get_dim_style()}]No collections found to update[/{get_dim_style()}]"
            )
            print_create_help(cmd.console)
            return None

        collections = [s.name for s in all_statuses]
        if scope is not None:
            collections = _apply_scope(cmd, scope, collections, simple=simple)
        foreign = _foreign(collections, collections_path)
        for name in foreign:
            _report_read_only(cmd, name, simple=simple)
        collections = [name for name in collections if name not in foreign]
        if read_only is not None:
            read_only.extend(foreign)

        if not simple and len(collections) > 1:
            # Collection names are user-controlled — escape the assembled
            # display string before it enters this markup f-string.
            names = escape(", ".join(f'"{n}"' for n in collections))
            cmd.console.print(
                f"\n[{get_heading_style()}]Updating {len(collections)} Collections: {names}[/{get_heading_style()}]"
            )
        return collections

    statuses = cmd.svc_status([collection], collections_path=collections_path)
    if not statuses:
        if output.active():
            from indexed.core.engine import collection_exists

            # Unlisted but on disk means the manifest cannot be read.
            unreadable = collection_exists(
                collection, collections_path=collections_path
            )
            output.fail_collection(collection, unreadable=unreadable)
        _stop(cmd, f"Collection '{collection}' not found", simple=simple)

    if _foreign([collection], collections_path):
        if output.active():
            output.fail(
                "collection_unavailable",
                _read_only_message(collection),
                "indexed index inspect",
            )
        if simple:
            print_json({"status": "error", "error": _read_only_message(collection)})
        else:
            _report_read_only(cmd, collection, simple=simple)
        raise typer.Exit(1)

    return [collection]


def capture_before_state(
    cmd: Any, *, collections: list[str], collections_path: str, simple: bool
) -> dict[str, Any]:
    """Snapshot each collection's pre-update inspect result.

    Raises ``typer.Exit(1)`` if any collection cannot be inspected before the
    update — the update deltas can't be computed without a baseline.
    """
    from ._checkout_index import inspect_bound

    before_data: dict[str, Any] = {}
    for coll_name in collections:
        inspect_result = inspect_bound(cmd.inspect, coll_name, collections_path)
        if not inspect_result:
            msg = f"Cannot inspect collection '{coll_name}' before update"
            if output.active():
                output.fail("collection_unavailable", msg, "indexed index inspect")
            _stop(cmd, msg, simple=simple)
        before_data[coll_name] = inspect_result[0]
    return before_data


def run_update_loop(
    cmd: Any,
    *,
    collections: list[str],
    before_data: dict[str, Any],
    update_wiring: dict[str, Any],
    collections_path: str,
    config_service: Any,
    simple: bool,
    noop_context: Any,
    create_phased_progress: Any,
    ensure_credentials: Any,
) -> UpdateOutcome:
    """Update each collection with individual progress.

    A per-collection failure must not abort the remaining collections
    (foundation/6 E8): every collection is attempted and failures are collected
    so a single bad collection can't leave later ones stale/unlisted.

    The lazy services + rendering seams are reached through ``cmd`` (the update
    command module) so tests patch one place. ``noop_context`` /
    ``create_phased_progress`` / ``ensure_credentials`` are passed in from the
    command instead — the command still owns those imports (and the UI-parity
    source scan expects ``create_phased_progress`` to live in ``update.py``),
    and reading them from the command's namespace preserves test patching.
    """
    outcome = UpdateOutcome()

    from pathlib import Path
    from indexed.core.engine import require_live_source
    from ._checkout_index import update_checkout, inspect_active

    report = None
    for coll_name in collections:
        if report is not None:
            report.close()
        # Start each collection with a clean in-memory overlay (R3): the shared
        # manifest_factory applies this collection's stored settings via
        # from_manifest, and connectors that set some keys conditionally (Outline)
        # would otherwise inherit a previous collection's overlay value. Mirrors
        # the create path's clear_overlay bracketing (_create_helpers.py).
        config_service.clear_overlay()
        report = CollectionReport(
            coll_name,
            collections_path,
            done="updated",
            before=before_data[coll_name],
        )

        # Get collection status to build proper SourceConfig
        coll_statuses = cmd.svc_status([coll_name], collections_path=collections_path)
        if not coll_statuses:
            cmd.print_error(f"Collection '{coll_name}' not found during update")
            outcome.failed_collections.append(coll_name)
            continue
        coll_status = coll_statuses[0]

        try:
            require_live_source(coll_name, collections_path=collections_path)
        except CoreError as exc:
            report.fail(exc)
            if simple:
                typer.echo(str(exc), err=True)
            else:
                cmd.print_error(str(exc))
            outcome.failed_collections.append(coll_name)
            continue

        # Ensure credentials are available for this source type
        source_type = getattr(coll_status, "source_type", None) or "localFiles"
        if source_type:
            try:
                ensure_credentials(source_type, config_service)
            except typer.Exit as exc:
                if exc.exit_code == CANCEL_EXIT_CODE:
                    raise
                # The reason is already printed; name the collection it cost.
                if not simple:
                    cmd.print_error(f"Collection '{coll_name}' was not updated")
                outcome.failed_collections.append(coll_name)
                continue

        if not coll_status.indexers:
            cmd.print_error(f"Collection '{coll_name}' has no indexers configured")
            outcome.failed_collections.append(coll_name)
            continue

        source_config = cmd.SourceConfig(
            name=coll_name,
            type=source_type,
            base_url_or_path="",
            indexer=coll_status.indexers[0],
        )

        if simple or cmd.is_verbose_mode():
            # Simple output / verbose mode: no progress display
            try:
                with noop_context():
                    update_checkout(
                        cmd,
                        source_config,
                        Path(collections_path) / coll_name,
                        update_wiring,
                    )
                outcome.successfully_updated.append(coll_name)
                if output.active():
                    rows = inspect_active(cmd, coll_name, collections_path)
                    report.succeed(rows[0] if rows else None)
            except UnsafeDeletionError as e:
                output.error(*output.classify(e))
                report.fail(e)
                # Stderr keeps the JSON on stdout clean.
                if simple:
                    typer.echo(str(e), err=True)
                else:
                    cmd.print_error(str(e))
                outcome.failed_collections.append(coll_name)
                continue
            except CoreError as exc:
                report.fail(exc)
                # An engine-routing precondition failure (mismatch / unknown
                # version / not-available) is not a per-collection processing
                # error — let it propagate with its full remedy-bearing message
                # to the CLI's top-level handler, rather than collapsing it into
                # a generic "Failed to update" (R2 surfacing).
                raise
            except Exception as e:
                report.fail(e)
                if not simple:
                    cmd.print_error(
                        f"Failed to update collection '{coll_name}': {str(e)}"
                    )
                outcome.failed_collections.append(coll_name)
                continue
        else:
            reader_cfg = _read_manifest_reader_config(coll_name, collections_path)
            _display_collection_update_header(
                coll_name, source_type, reader_cfg, console=cmd.console
            )

            try:
                with create_phased_progress(title=None) as phased:
                    update_checkout(
                        cmd,
                        source_config,
                        Path(collections_path) / coll_name,
                        update_wiring,
                        phased,
                    )
            except UnsafeDeletionError as e:
                cmd.print_error(str(e))
                outcome.failed_collections.append(coll_name)
                continue
            except CoreError:
                raise
            except Exception as e:
                cmd.print_error(f"Collection '{coll_name}' update failed: {e}")
                outcome.failed_collections.append(coll_name)
                continue

            outcome.successfully_updated.append(coll_name)
            cmd.console.print()
            after_result = inspect_active(cmd, coll_name, collections_path)
            print_success(f"Collection '{coll_name}' checked")
            if after_result:
                after_info = after_result[0]
                before_info = before_data[coll_name]
                cmd._format_update_comparison(before_info, after_info)
                outcome.total_docs += after_info.number_of_documents
                outcome.total_chunks += after_info.number_of_chunks
                outcome.docs_delta += (
                    after_info.number_of_documents - before_info.number_of_documents
                )
                outcome.chunks_delta += (
                    after_info.number_of_chunks - before_info.number_of_chunks
                )
                outcome.updated_collections.append(
                    {
                        "name": coll_name,
                        "documents": after_info.number_of_documents,
                        "chunks": after_info.number_of_chunks,
                        "documents_delta": after_info.number_of_documents
                        - before_info.number_of_documents,
                        "chunks_delta": after_info.number_of_chunks
                        - before_info.number_of_chunks,
                    }
                )
                cmd.console.print(
                    render_user_text(
                        f"  {inspect_command(coll_name, collections_path)}",
                    ),
                    soft_wrap=True,
                )
            cmd.console.print()

    if report is not None:
        report.close()
    return outcome


def aggregate_simple_outcome(
    cmd: Any,
    outcome: UpdateOutcome,
    before_data: dict[str, Any],
    collections_path: str,
) -> None:
    """Fill in the JSON-mode totals for each successfully updated collection.

    The simple-output loop only records which collections succeeded; the
    per-collection document/chunk counts (and deltas vs the before-state) are
    computed here by re-inspecting, mirroring the pre-refactor command body.
    """
    for coll_name in outcome.successfully_updated:
        from ._checkout_index import inspect_active

        inspect_result = inspect_active(cmd, coll_name, collections_path)
        if inspect_result:
            after_info = inspect_result[0]
            before_info = before_data[coll_name]
            outcome.total_docs += after_info.number_of_documents
            outcome.total_chunks += after_info.number_of_chunks
            outcome.updated_collections.append(
                {
                    "name": coll_name,
                    "documents": after_info.number_of_documents,
                    "chunks": after_info.number_of_chunks,
                    "documents_delta": after_info.number_of_documents
                    - before_info.number_of_documents,
                    "chunks_delta": after_info.number_of_chunks
                    - before_info.number_of_chunks,
                }
            )


def build_result_summary_text(num_collections: int, outcome: UpdateOutcome) -> str:
    """Compose the multi-collection result line (shown only for >1 collection)."""
    num_succeeded = num_collections - len(outcome.failed_collections)
    total_docs = outcome.total_docs
    total_chunks = outcome.total_chunks
    docs_delta = outcome.docs_delta
    chunks_delta = outcome.chunks_delta

    if docs_delta == 0 and chunks_delta == 0:
        return (
            f"Checked {num_succeeded} collections "
            f"({total_docs} documents, {total_chunks} chunks)"
        )

    changes = []
    if docs_delta > 0:
        changes.append(f"+{docs_delta} documents")
    elif docs_delta < 0:
        changes.append(f"{docs_delta} documents")
    if chunks_delta > 0:
        changes.append(f"+{chunks_delta} chunks")
    elif chunks_delta < 0:
        changes.append(f"{chunks_delta} chunks")
    change_str = ", ".join(changes) if changes else "metadata updated"
    return (
        f"Updated {num_succeeded} Collections: {change_str} "
        f"(now {total_docs} documents, {total_chunks} chunks)"
    )
