"""Inspect command - Show indexed collections or detailed info about a specific collection.

This command both fetches collection data (using the core inspect() service) AND
contains all formatter logic (previously in inspect_formatter.py) for displaying
with Rich or JSON. Presentation and command logic are now unified in this file.
"""

from os.path import abspath
from typing import Dict, List, Optional, TYPE_CHECKING

import typer
from rich.table import Table

from indexed.core.result_identity import strip_control
from indexed.core.errors import LegacyCollectionError

from ...utils.console import console, render_user_text
from ... import output
from ...utils.simple_output import is_simple_output, print_json
from ...utils.storage_info import print_workspace_summary, report_selection_notices
from ...utils.components import (
    get_dim_style,
    create_summary,
    print_error,
)
from ...utils.components.info_row import print_fact_rows
from ...utils.components.theme import locator_heading

if TYPE_CHECKING:
    from indexed.core.engine import CollectionInfo, EngineDescriptor

# ---- Use format_size and format_time from @format.py ----
from ...utils.format import format_size, format_source_type, format_time


def _format_engine_indicator(desc: "Optional[EngineDescriptor]") -> Optional[str]:
    """Human engine indicator (R13): ``v1`` or ``v2 · <provider> · <model> · <store>``.

    Additive — it never rewrites an existing row, so a v1-only listing gains at
    most one new "Engine" line and existing lines stay byte-stable (R6).
    """
    if desc is None:
        return None
    if desc.engine_version == "2":
        parts = ["v2"]
        if desc.embedding_provider:
            parts.append(desc.embedding_provider)
        if desc.embedding_model:
            parts.append(desc.embedding_model)
        if desc.vector_store:
            parts.append(desc.vector_store)
        return " · ".join(parts)
    return f"v{desc.engine_version}"


def _build_collection_rows(
    coll: "CollectionInfo",
    engine: "Optional[EngineDescriptor]" = None,
) -> list[tuple[str, str]]:
    """Build standard info rows for a collection.

    Storage names the collection directory. Source names the files it reads.
    """
    rows = []
    indicator = _format_engine_indicator(engine)
    if indicator:
        rows.append(("Engine", indicator))
    if getattr(coll, "engine_version", "2") == "1":
        error = LegacyCollectionError(coll.name, str(coll.relative_path))
        rows.append(("Rebuild", str(error)))
    rows.append(("Type", coll.source_type or "Unknown"))
    if coll.relative_path:
        rows.append(("Storage", abspath(coll.relative_path)))
    if coll.source_path:
        rows.append(("Source", coll.source_path))
    if coll.source_url:
        rows.append(("URL", coll.source_url))
    if coll.source_query:
        rows.append(("Query", coll.source_query))
    if not (coll.source_path or coll.source_url or coll.source_query):
        rows.append(("Source", "not recorded"))
    rows.append(("Documents", str(coll.number_of_documents)))
    rows.append(("Chunks", str(coll.number_of_chunks)))
    if coll.disk_size_bytes:
        rows.append(("Size", format_size(coll.disk_size_bytes)))
    if coll.index_size_bytes:
        rows.append(("Index", format_size(coll.index_size_bytes)))
    if coll.created_time:
        rows.append(("Created", format_time(coll.created_time)))
    if coll.updated_time:
        rows.append(("Updated", format_time(coll.updated_time)))
    verdict = getattr(coll, "freshness", None)
    if isinstance(verdict, dict):
        # The verdict's own `summary` is the single wording used by every
        # surface (search advisory, MCP), so it is never re-worded here.
        rows.append(("Freshness", str(verdict.get("summary") or verdict.get("status"))))
    failure = getattr(coll, "refresh", None)
    if isinstance(failure, dict):
        rows.append(
            (
                "Refresh",
                f"failed {failure.get('consecutive_failures')} times, next attempt "
                f"{failure.get('next_attempt_at')}: {failure.get('error')}",
            )
        )
    return rows


def format_collection_list(
    collections: List["CollectionInfo"],
    verbose: bool = False,
    engines: "Optional[Dict[str, EngineDescriptor]]" = None,
) -> None:
    """Display a list of collections with optional verbose detail."""
    engines = engines or {}
    if verbose:
        _show_verbose_list(collections, engines)
    else:
        _show_brief_list(collections)


def _show_brief_list(collections: List["CollectionInfo"]) -> None:
    """Compare the same collection facts side by side or in stacked rows."""
    console.print(
        locator_heading("Collections", f"{len(collections)} indexed", target=console)
    )
    labels = ("Collection", "Source", "Documents", "Chunks", "Updated", "Freshness")
    table = Table(box=None, pad_edge=False, header_style="bold")
    wide = console.width >= 80
    if wide:
        for label in labels:
            table.add_column(label, min_width=len(label), overflow="fold")
    for coll in collections:
        verdict = coll.freshness or {}
        values = (
            coll.name,
            format_source_type(coll.source_type),
            str(coll.number_of_documents),
            str(coll.number_of_chunks),
            format_time(coll.updated_time),
            (
                "Rebuild required"
                if getattr(coll, "engine_version", "2") == "1"
                else str(verdict.get("status") or "not recorded")
            ),
        )
        if wide:
            table.add_row(
                *(
                    render_user_text(strip_control(value), target=console)
                    for value in values
                )
            )
        else:
            console.print()
            console.print(
                render_user_text(strip_control(coll.name), "bold", target=console),
                soft_wrap=True,
            )
            print_fact_rows(console, list(zip(labels[1:], values[1:], strict=True)))
    if wide:
        console.print(table)
    total_docs = sum(coll.number_of_documents for coll in collections)
    total_chunks = sum(coll.number_of_chunks for coll in collections)
    console.print(
        create_summary("Total", f"{total_docs} documents, {total_chunks} chunks")
    )


def _show_verbose_list(
    collections: List["CollectionInfo"],
    engines: "Dict[str, EngineDescriptor]",
) -> None:
    """Show detailed collection info for all collections."""
    console.print(
        locator_heading("Collections", f"{len(collections)} indexed", target=console)
    )

    total_docs = 0
    total_chunks = 0
    total_size = 0

    for coll in collections:
        total_docs += coll.number_of_documents
        total_chunks += coll.number_of_chunks
        if coll.disk_size_bytes:
            total_size += coll.disk_size_bytes

        console.print()
        console.print(
            render_user_text(strip_control(coll.name), "bold", target=console),
            soft_wrap=True,
        )
        print_fact_rows(console, _build_collection_rows(coll, engines.get(coll.name)))

    console.print()
    console.print(
        create_summary(
            "Total",
            f"{total_docs} documents, {total_chunks} chunks, {format_size(total_size)}",
        )
    )
    console.print()


def format_collection_detail(
    info: "CollectionInfo", engine: "Optional[EngineDescriptor]" = None
) -> None:
    """Display detailed information about a specific collection."""
    console.print(
        locator_heading(f"{info.name} Collection Details:", target=console),
        soft_wrap=True,
    )
    print_fact_rows(console, _build_collection_rows(info, engine))


def _engine_json_fields(
    engine: "Optional[EngineDescriptor]",
) -> Dict[str, Optional[str]]:
    """R13 engine fields for the machine-readable inspect JSON (each row)."""
    return {
        "engine": engine.engine_version if engine else None,
        "embedding_model": engine.embedding_model if engine else None,
        "embedding_provider": engine.embedding_provider if engine else None,
        "vector_store": engine.vector_store if engine else None,
    }


def _source_json_fields(coll: "CollectionInfo") -> Dict[str, Optional[str]]:
    """#108 source/storage fields, shared by both JSON shapes.

    ``path`` keeps its historical value and meaning (the collection's storage
    directory) byte-for-byte; ``storage_path`` is the unambiguous name for it.
    The source fields are ``null`` when the manifest records nothing.
    """
    fields = {
        "storage_path": coll.relative_path,
        "source_path": coll.source_path,
        "source_url": coll.source_url,
        "source_query": coll.source_query,
    }
    if getattr(coll, "engine_version", "2") == "1":
        fields["migration_required"] = str(
            LegacyCollectionError(coll.name, str(coll.relative_path))
        )
    return fields


def _refresh_json_fields(coll: "CollectionInfo") -> Dict[str, dict]:
    """Present only while a server's last refresh of the collection failed."""
    failure = getattr(coll, "refresh", None)
    return {"refresh": failure} if isinstance(failure, dict) else {}


def _collection_record(
    info: "CollectionInfo",
    engine: "Optional[EngineDescriptor]" = None,
    checkouts: list[dict] | None = None,
) -> Dict[str, object]:
    """One collection as every JSON shape of this command states it."""
    record: Dict[str, object] = {
        "name": info.name,
        **_engine_json_fields(engine),
        "source_type": info.source_type,
        "path": info.relative_path,
        **_source_json_fields(info),
        "number_of_documents": info.number_of_documents,
        "number_of_chunks": info.number_of_chunks,
        "disk_size_bytes": info.disk_size_bytes,
        "index_size_bytes": info.index_size_bytes,
        "created_time": info.created_time,
        "updated_time": info.updated_time,
        "freshness": getattr(info, "freshness", None),
        **_refresh_json_fields(info),
    }
    if checkouts:
        record["checkouts"] = checkouts
    return record


def _set_envelope_data(
    collections: List["CollectionInfo"],
    engines: "Optional[Dict[str, EngineDescriptor]]" = None,
    checkouts: list[dict] | None = None,
) -> None:
    """``indexed.cli/1`` data: the records and their totals."""
    engines = engines or {}
    output.set_data(
        {
            "collections": [
                _collection_record(c, engines.get(c.name), checkouts)
                for c in collections
            ],
            "totals": {
                "collections": len(collections),
                "documents": sum(c.number_of_documents for c in collections),
                "chunks": sum(c.number_of_chunks for c in collections),
                "size_bytes": sum(c.disk_size_bytes or 0 for c in collections),
            },
        }
    )


def format_collection_json(
    info: "CollectionInfo",
    engine: "Optional[EngineDescriptor]" = None,
    *,
    checkouts: list[dict] | None = None,
) -> None:
    """Display collection info as JSON."""
    print_json(_collection_record(info, engine, checkouts))


def format_collections_json(
    collections: List["CollectionInfo"],
    engines: "Optional[Dict[str, EngineDescriptor]]" = None,
) -> None:
    """Display a list of collections in JSON."""
    engines = engines or {}
    print_json([_collection_record(c, engines.get(c.name)) for c in collections])


# ---- END FORMATTER LOGIC ----


def inspect_collections(
    ctx: typer.Context,
    name: str = typer.Argument(None, help="Collection name to inspect in detail"),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Show detailed information for all collections"
    ),
) -> None:
    """Show all indexed collections or inspect a specific collection.

    Examples:
        indexed inspect                            # List all collections
        indexed inspect my-collection              # Detailed info about specific collection
        indexed inspect --verbose                  # Detailed info about all collections
        indexed --simple-output inspect            # JSON output
    """
    # Use module-level lazy-loaded services (supports mocking in tests)
    from . import inspect as this_module
    from indexed.cli.composition import resolve_collections_context

    output.require_collection_name(name)

    inspect_svc = this_module.inspect
    collection_exists_svc = this_module.collection_exists
    engine_descriptors_svc = this_module.engine_descriptors

    mode_override = ctx.obj.get("mode_override") if ctx.obj else None
    # A store command resolves its definition permissively: an entry the store
    # cannot serve yet is a bootstrap step, not a refusal (#344 follow-up).
    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=False
    )
    collections_path = str(cli_ctx.collections_path)
    output.set_store(cli_ctx)
    simple = is_simple_output()
    compact = not (simple or name or verbose)
    selection = getattr(cli_ctx, "selection", None)
    unresolved = getattr(selection, "unresolved", ())
    report_selection_notices(cli_ctx, include_unresolved=not compact, detailed=True)

    # Pass an explicit --engine through so the facade raises on a wrong engine
    # (R2); omit when unset so v1 behavior is unchanged.
    engine_flag = ctx.obj.get("engine") if ctx.obj else None
    engine_kwargs = {"engine": engine_flag} if engine_flag is not None else {}

    def _descriptors_for(
        colls: List["CollectionInfo"],
    ) -> Dict[str, "EngineDescriptor"]:
        """Engine identity (R13) for the collections about to be displayed.

        Reads only manifests (no index/model). Never fails the command — the
        facade helper omits anything it can't classify.
        """
        names = [c.name for c in colls]
        return {
            d.name: d
            for d in engine_descriptors_svc(names, collections_path=collections_path)
        }

    # Fetch collection info from core - this is connection-agnostic
    if name:
        # Inspect specific collection (no progress bar)
        collections = inspect_svc(
            [name], collections_path=collections_path, **engine_kwargs
        )

        # Check if collection exists and has valid data
        if not collections or collections[0].number_of_documents == 0:
            # Check if it truly doesn't exist vs just being empty
            all_collections = inspect_svc(collections_path=collections_path)
            exists = any(c.name == name for c in all_collections)

            if not exists:
                # inspect() OMITS collections whose manifest can't be read
                # (foundation/6 E1) — but a directory that still exists on
                # disk, corrupt or not, deserves an honest status rather than
                # a misleading "not found" (foundation/6 regression fix).
                if collection_exists_svc(
                    name, collections_path=collections_path, **engine_kwargs
                ):
                    if output.active():
                        output.fail_collection(name, unreadable=True)
                    print_error(f"Collection '{name}' is corrupt or unreadable")
                    console.print()
                    raise typer.Exit(1)

                if output.active():
                    output.fail_collection(name)
                print_error(f"Collection '{name}' not found")
                if all_collections:
                    console.print(
                        f"\n[{get_dim_style()}]Available collections:[/{get_dim_style()}]"
                    )
                    for coll in all_collections:
                        console.print(
                            render_user_text(
                                f"  - {strip_control(coll.name)}", target=console
                            )
                        )
                console.print()
                raise typer.Exit(1)

        # Format and display single collection
        descriptors = _descriptors_for(collections[:1])
        engine = descriptors.get(collections[0].name)
        from pathlib import Path
        from indexed.config.checkout_generations import (
            inspect_checkouts,
            lease_checkout,
        )

        directory = Path(collections_path) / name
        variants = inspect_checkouts(Path.cwd(), directory)
        if any(row["status"] in ("active", "read-only") for row in variants):
            with lease_checkout(None, directory, read_foreign=True) as (active, _):
                collections = inspect_svc(
                    [name], collections_path=str(active.parent), **engine_kwargs
                )
        if output.active():
            _set_envelope_data(collections[:1], descriptors, variants)
        elif simple:
            if variants:
                format_collection_json(collections[0], engine, checkouts=variants)
            else:
                format_collection_json(collections[0], engine)
        else:
            format_collection_detail(collections[0], engine)
            for row in variants:
                console.print(
                    render_user_text(f"{row['status']}  {row['ref']}  {row['root']}")
                )
    else:
        # List all collections (no progress bar)
        collections = inspect_svc(collections_path=collections_path)
        # A definition's missing entries are already reported with the store.
        if output.active() and selection is None:
            from ...collection_report import warn_dropped

            warn_dropped(collections_path, {c.name for c in collections})

        if not collections:
            if output.active():
                _set_envelope_data([])
            elif simple:
                console.print("\nNo collections found", style=get_dim_style())
                console.print(
                    f"[{get_dim_style()}]Get started: indexed index create [source][/{get_dim_style()}]"
                )
            else:
                heading = locator_heading("Collections", target=console)
                heading.append("  0 indexed")
                console.print(heading)
        else:
            descriptors = _descriptors_for(collections)
            if output.active():
                _set_envelope_data(collections, descriptors)
            elif simple:
                format_collections_json(collections, descriptors)
            else:
                format_collection_list(
                    collections, verbose=verbose, engines=descriptors
                )

        if (compact and unresolved) or not (simple or unresolved or collections):
            print_workspace_summary(console, selection, suggest_create=True)


def __getattr__(name: str):
    """Lazy load heavy dependencies for tests and performance."""
    if name == "inspect":
        from indexed.core.engine import inspect

        return inspect
    elif name == "collection_exists":
        from indexed.core.engine import collection_exists

        return collection_exists
    elif name == "engine_descriptors":
        from indexed.core.engine import engine_descriptors

        return engine_descriptors
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


# For Typer command registration
app = typer.Typer(help="Inspect indexed collections")
app.command(name="inspect")(inspect_collections)
