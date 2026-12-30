"""Search command for querying collections.

Thin command: parses args, resolves collections, runs the core search service,
and delegates all result rendering to ``search_render`` (thin command, fat
services — issue #119).
"""

import json
import time
from pathlib import Path
from typing import Any, Dict, List, NoReturn, Optional

import typer

from ...search_sources import declare_sources, scope_of
from ...utils.logging import is_verbose_mode
from ... import output
from ...utils import prompts
from ...utils.simple_output import is_simple_output, print_json
from ...utils.console import console
from contextlib import nullcontext
from ...utils.progress_bar import (
    build_search_scope_label,
    create_phased_progress,
)
from ...utils.components.theme import (
    get_dim_style,
)
from ...utils.components import print_error, print_info
from ...errors import exit_code_for, format_cli_error
from indexed.core.errors import CoreError, EmptyQueryError
from indexed.core.facade_config import evidence_options
from indexed.config.errors import ConfigurationError
from indexed.config.storage import get_collections_path, get_global_root
from indexed.utils.publish_lock import reading
from .search_render import format_search_results, quota_filled
from .search_envelope import effective_limits, emit_search
from .search_view import rerun_flags, source_roots

app = typer.Typer(help="Search collections")


def _load_search_config():
    """Resolve the same search settings as MCP."""
    from indexed.core.facade_config import resolve_search_config

    return resolve_search_config()


def _files_base_path(collections_path: str, name: str) -> str | None:
    """Resolve the recorded files root for Git option validation."""
    from indexed.core.engine import require_live_source

    from indexed.config.checkout_generations import resolve_checkout

    collection_dir = Path(collections_path) / name
    checkout = resolve_checkout(None, collection_dir)
    if checkout:
        return str(checkout.root / checkout.source_path)
    try:
        with reading(collection_dir):
            raw = json.loads(
                (collection_dir / "manifest.json").read_text(encoding="utf-8")
            )
    except OSError, ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    reader = raw.get("reader")
    if not isinstance(reader, dict):
        return None
    if reader.get("type") not in {"localFiles", "files"}:
        return None
    base = reader.get("basePath")
    if not isinstance(base, str) or not base:
        return None
    require_live_source(name, collections_path=collections_path)
    return base


# ``_changed_since_problems`` kinds: a "ref" problem is a broken request (the ref
# does not resolve) and always fails; a "shape" problem is a collection that
# cannot carry the filter at all — fatal when the user named that collection,
# a per-collection warning (the renderers') when searching everything.
_REF_PROBLEM = "ref"
_SHAPE_PROBLEM = "shape"


def _changed_since_problems(
    ref: str, collections_path: str, names: list[str]
) -> list[tuple[str, str]]:
    """``(kind, message)`` for every searched collection that cannot honour ``ref``.

    Up-front validation: a typo'd ref — or a files collection with no git repo
    behind it — must fail loud, never render as "everything changed" /
    "nothing changed" (``changed_paths`` returns None and retrieval then skips
    the filter). What stays a warning is the heterogeneous "search everything"
    case, where a Jira collection would otherwise veto the whole search.
    """
    from indexed.utils import git_meta

    problems: list[tuple[str, str]] = []
    for name in names:
        try:
            base_path = _files_base_path(collections_path, name)
        except (CoreError, ConfigurationError, OSError, ValueError) as exc:
            problems.append(
                (
                    _SHAPE_PROBLEM,
                    f"--changed-since '{ref}' cannot be applied to collection "
                    f"'{name}': {exc}",
                )
            )
            continue
        if base_path is None:
            problems.append(
                (
                    _SHAPE_PROBLEM,
                    f"--changed-since '{ref}' cannot be applied: collection "
                    f"'{name}' has no files reader",
                )
            )
            continue
        repo = git_meta.repo_toplevel(base_path)
        if repo is None:
            problems.append(
                (
                    _SHAPE_PROBLEM,
                    f"--changed-since '{ref}' cannot be applied: collection "
                    f"'{name}' is not inside a git repository",
                )
            )
            continue
        if git_meta.changed_paths(repo, ref) is None:
            problems.append(
                (
                    _REF_PROBLEM,
                    f"--changed-since '{ref}' is not a valid git ref in {repo}",
                )
            )
            continue
    return problems


def _stop(message: str, *, simple: bool, exit_code: int = 1) -> NoReturn:
    """End the search as text: a JSON error object, or a printed one."""
    if simple:
        print_json({"error": message})
    else:
        print_error(message)
    raise typer.Exit(exit_code)


@app.command()
def search(
    ctx: typer.Context,
    query: Optional[str] = typer.Argument(None, help="Search query"),
    collection: Optional[List[str]] = typer.Option(
        None,
        "--collection",
        "-c",
        help="Collection to search; repeat to search several",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        "-l",
        help=(
            "Results to show: per collection in --compact and --no-content, "
            "in total in the passage view (default: configured "
            "core.v2.search.max_docs)"
        ),
    ),
    min_relevance: Optional[float] = typer.Option(
        None,
        "--min-relevance",
        help=(
            "Minimum unified relevance (0-1) for a hit to be kept; 0 shows the "
            "nearest anyway. Default: core.v2.search.min_relevance (0.45, "
            "measured on a real corpus)."
        ),
    ),
    rerank: Optional[bool] = typer.Option(
        None,
        "--rerank/--no-rerank",
        # Config key written UNBRACKETED, exactly like --limit's
        # `core.v2.search.max_docs` above: Rich parses `[core.v2.rerank]` as a
        # markup tag and silently drops it from the rendered --help, taking the
        # one fact this help text exists to convey with it.
        help=(
            "Rerank results with a cross-encoder (v2 collections only; "
            "overrides core.v2.rerank for this search)."
        ),
    ),
    prerank: Optional[bool] = typer.Option(
        None,
        "--prerank/--no-prerank",
        help="Promote exact scoped paths, tracker keys and definitions (core.v2.search.prerank).",
        rich_help_panel="Evidence and ranking",
    ),
    evidence_mode: Optional[str] = typer.Option(
        None,
        "--evidence-mode",
        help="Return lead matches or targeted supporting passages (lead, targeted).",
        rich_help_panel="Evidence and ranking",
    ),
    max_response_bytes: Optional[int] = typer.Option(
        None,
        "--max-response-bytes",
        min=1,
        help="Bound the compact UTF-8 search body in bytes.",
        rich_help_panel="Evidence and ranking",
    ),
    changed_since: Optional[str] = typer.Option(
        None,
        "--changed-since",
        help=(
            "Only results from files changed since a git ref, tag or commit, "
            "including uncommitted and untracked changes (v2 files collections)"
        ),
    ),
    git_provenance: Optional[bool] = typer.Option(
        None,
        "--git-provenance/--no-git-provenance",
        # Config key written UNBRACKETED for the same reason as --rerank above.
        help=(
            "Show the commit and author that last touched each result file "
            "(v2 files collections; overrides core.v2.search.git_provenance)"
        ),
    ),
    git_line_blame: Optional[bool] = typer.Option(
        None,
        "--git-line-blame/--no-git-line-blame",
        help=(
            "Attribute each matched chunk to the commit that last touched its "
            "own lines, for chunks that record a line span (v2 files "
            "collections; overrides core.v2.search.git_line_blame)"
        ),
    ),
    git_rerank: Optional[bool] = typer.Option(
        None,
        "--git-rerank/--no-git-rerank",
        help=(
            "Re-rank results by git recency, churn and author signals (v2 files "
            "collections; overrides core.v2.search.git_rerank)"
        ),
    ),
    freshness: bool = typer.Option(
        False,
        "--freshness",
        help=(
            "Warn when a collection's index is behind its source working tree "
            "(files collections with a git baseline)"
        ),
    ),
    compact: bool = typer.Option(
        False, "--compact", help="Show compact list instead of cards"
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help=(
            "Print the documented machine payload (schema indexed.search/1) "
            "instead of the human view; same shape as the MCP tools. "
            "Ignores --compact/--no-content."
        ),
    ),
    no_content: bool = typer.Option(
        False, "--no-content", help="Hide content previews"
    ),
    interactive: bool = typer.Option(
        False,
        "--interactive",
        "-i",
        help="Browse the results: expand, open or reference a hit",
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
    """Search across collections using semantic similarity.

    Examples:
        indexed search "machine learning"              # Search all collections
        indexed search "bug fix" -c jira              # Search specific collection
        indexed search "bug fix" -c jira -c docs      # Search exactly these
        indexed search "API docs" --compact           # Compact list view
        indexed search "error handling" --no-content  # Hide content previews
        indexed search "rerank" --json                # Machine payload (indexed.search/1)
    """
    # Use module-level lazy-loaded services (supports mocking in tests)
    from . import search as this_module

    if interactive:
        from ...search_browser import require_browser

        require_browser(ctx, json_output)

    names = list(dict.fromkeys(collection or []))
    if query is None:
        from ...wizards import ask_search

        query, picked = ask_search(ctx, names[0] if names else None)
        names = names or ([picked] if picked else [])
        # A repeated search from the browser keeps the picked collection.
        ctx.params["collection"] = names

    for name in names:
        output.require_collection_name(name)

    if min_relevance is not None and not 0.0 <= min_relevance <= 1.0:
        raise typer.BadParameter("--min-relevance must be between 0 and 1")
    if evidence_mode is not None and evidence_mode not in ("lead", "targeted"):
        raise typer.BadParameter("--evidence-mode must be lead or targeted")

    svc_search = this_module.svc_search
    source_config_class = this_module.SourceConfig
    status_svc = this_module.status
    setup_root_logger_svc = this_module.setup_root_logger

    # Setup logging based on options
    effective_level = log_level or ("INFO" if verbose else None)
    setup_root_logger_svc(level_str=effective_level, json_mode=json_logs)

    # --json is the documented machine mode; the global --simple-output flag
    # (INDEXED_SIMPLE_OUTPUT) stays supported as its legacy alias. Both emit
    # the SAME payload as the MCP tools (schema indexed.search/1).
    simple = is_simple_output() or json_output

    # A blank query is refused before the store is touched: the core facade
    # raises the same error for every caller, but the CLI owns its own error
    # shape — `{error}` on stdout under --json (never a Rich panel a parser
    # chokes on), a plain sentence otherwise — and it must not print a
    # "Best Matched Search Result" for a request that matches nothing.
    if not query or not query.strip():
        exc = EmptyQueryError()
        if output.active():
            output.fail_exception(exc)
        _stop(format_cli_error(exc), simple=simple, exit_code=exit_code_for(exc))

    from indexed.cli.composition import resolve_collections_context

    mode_override = ctx.obj.get("mode_override") if ctx.obj else None
    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=False
    )
    collections_path = str(cli_ctx.collections_path)
    workspace = getattr(cli_ctx, "workspace", None)
    workspace = workspace if isinstance(workspace, Path) else None
    selection = getattr(cli_ctx, "selection", None)
    output.set_store(cli_ctx)
    # No definition and the global store (not --local, not a legacy pointer).
    global_fallback = (
        selection is None
        and getattr(cli_ctx, "mode", None) != "local"
        and Path(collections_path) == get_collections_path(get_global_root())
    )

    # Notices the resolver produced (deprecated pointer, ignored --local) belong
    # to whoever owns the output stream: plain text on stderr under --json /
    # --simple-output, where stdout is a parseable envelope.
    for notice in getattr(cli_ctx, "warnings", ()):
        if simple:
            typer.echo(notice, err=True)
        else:
            print_info(notice)

    # Keep accepting the explicit v2 selector used by existing scripts.
    engine_flag = ctx.obj.get("engine") if ctx.obj else None
    engine_kwargs = {"engine": engine_flag} if engine_flag is not None else {}

    # --rerank/--no-rerank overrides [core.v2.rerank] enabled for this one
    # search (v2 only); omitted (None, the default) means "use the
    # configured default" — same None-means-config-default idiom as --limit.
    rerank_kwargs: dict[str, Any] = {"rerank": rerank} if rerank is not None else {}
    if prerank is not None:
        rerank_kwargs["prerank"] = prerank

    # Display storage mode indicator (not in verbose/simple mode, to keep logs clean)
    if not is_verbose_mode() and not simple:
        from ...utils.storage_info import display_storage_mode_for_command

        # Search is the one command that degrades past a vanished selected
        # collection (the payload names it per source) — #340 R4.
        display_storage_mode_for_command(console, strict_selection=False)

    # Determine collections to search
    skipped_results: Dict[str, Dict[str, str]] = {}
    declarations: Optional[List[Dict[str, Any]]] = None
    if not names:
        # Search all collections — or, with a definition, the ones it selects.
        # A selected collection the store no longer serves does NOT abort the
        # query (#340 R4): it was never searched, so the payload must say so per
        # source while the others still answer. It stays out of `collections`.
        all_statuses = status_svc(collections_path=collections_path)
        if output.active() and selection is None:
            from ...collection_report import warn_dropped

            warn_dropped(collections_path, {status.name for status in all_statuses})
        if selection is not None:
            by_name = {status.name: status for status in all_statuses}
            all_statuses = [
                by_name[name] for name in selection.names if name in by_name
            ]
        intended_names, unresolved_entries = scope_of(selection, all_statuses)
        declarations = declare_sources(
            names=intended_names,
            statuses=all_statuses,
            unresolved=unresolved_entries,
        )
        for entry in unresolved_entries:
            notice = str(getattr(entry, "reason", "source is missing"))
            skipped_results[str(getattr(entry, "name", ""))] = {"error": notice}
            if simple:
                typer.echo(notice, err=True)
            else:
                print_error(notice)
        if not all_statuses and not intended_names:
            if output.active():
                # Falls through to the empty payload below.
                output.warn("no_collections", "No collections found")
            elif simple:
                print_json({"error": "No collections found"})
                return
            else:
                console.print(
                    f"\n[{get_dim_style()}]No collections found to search[/{get_dim_style()}]"
                )
                from ...utils.storage_info import print_create_help

                print_create_help(console)
                return

        collections_to_search = [s.name for s in all_statuses]
    else:
        declarations = None
        # Search the named collections
        statuses = status_svc(names, collections_path=collections_path)
        found = {status.name for status in statuses}
        absent = [n for n in names if n not in found]
        if len(names) > 1:  # an unreadable one is named in `sources` instead
            absent = [n for n in absent if not (Path(collections_path) / n).is_dir()]
        if absent:
            missing = absent[0]
            if output.active():
                unreadable = (Path(collections_path) / missing).is_dir()
                output.fail_collection(missing, unreadable=unreadable)
            # A JSON error body still exits non-zero, never 0 (foundation/6 E1).
            _stop(f"Collection '{missing}' not found", simple=simple)

        # One unusable named collection keeps the error answer below instead.
        if len(names) > 1 or statuses[0].indexers:
            declarations = declare_sources(names=names, statuses=statuses)
        collections_to_search = names
        outside = [n for n in names if selection is not None and n not in selection]
        if outside:
            from indexed.config.checkout_generations import is_managed

            if any(is_managed(Path(collections_path) / name) for name in outside):
                message = "Checkout collection outside workspace scope."
                if output.active():
                    output.fail("collection_unavailable", message)
                _stop(message, simple=simple)
        for name in outside:
            # R5: the definition is a default scope, not an access boundary. An
            # explicit --collection outside it still runs, but never silently.
            notice = (
                f"Collection '{name}' is outside the workspace selection in "
                f"'{getattr(selection, 'path', None)}'; searching it anyway."
            )
            output.warn("outside_selection", notice)
            if simple:
                typer.echo(notice, err=True)
            else:
                print_info(notice)

    # Build search configs for all collections, reusing the status objects
    # already fetched above rather than re-querying per name: a second lookup
    # that came back empty (collection removed/corrupted between calls) used
    # to raw-IndexError on `coll_status.indexers[0]` (foundation/6 E1). A
    # per-collection guard here means one bad collection is skipped and
    # reported instead of crashing the whole search.
    status_by_name = {s.name: s for s in (statuses if names else all_statuses)}
    search_configs = {}
    declared_notice = {
        str(entry["collection"]): str(entry["error"])
        for entry in declarations or ()
        if entry.get("error")
    }
    for coll_name in collections_to_search:
        coll_status = status_by_name.get(coll_name)
        if coll_status is None or not coll_status.indexers:
            # Machine mode owns stdout: the notice is still reported, but on
            # stderr, so `--json`'s stdout stays parseable (same rule as the
            # --rerank notice below). The payload says the same sentence for
            # the same source (#340): one failure, one wording.
            notice = declared_notice.get(coll_name) or (
                f"Collection '{coll_name}' is unavailable, skipping"
            )
            skipped_results[coll_name] = {"error": notice}
            if simple:
                typer.echo(notice, err=True)
            else:
                print_error(notice)
            continue
        # A legacy source only contributes an upgrade error. Its historical
        # reader name may predate the current SourceConfig values.
        source_type = "localFiles"
        if getattr(coll_status, "engine_version", "2") != "1":
            source_type = getattr(coll_status, "source_type", None) or source_type
        search_configs[coll_name] = source_config_class(
            name=coll_name,
            type=source_type,
            base_url_or_path="",
            indexer=coll_status.indexers[0],
        )

    collections_to_search = [c for c in collections_to_search if c in search_configs]

    # Resolve effective search limits: an explicit --limit always wins (and
    # keeps the historical max_chunks = limit * 3 ratio); otherwise fall back
    # to the registered [core.v2.search] section so CLI and MCP agree on the
    # same query (foundation/6 E12). Both are OUTPUT caps: the hybrid fusion
    # pool is the scope (core/v2/retrieval.py::_fusion_depth), so the fused
    # relevance and the abstention verdict cannot move with the number of results
    # asked for (the reranker's own candidate window is a separate policy).
    search_cfg = _load_search_config()
    requested_mode = (
        "targeted" if evidence_mode == "targeted" else "lead" if evidence_mode else None
    )
    mode, budget = evidence_options(search_cfg, requested_mode, max_response_bytes)
    if requested_mode is not None or mode == "targeted":
        engine_kwargs["evidence_mode"] = mode
    bounded = mode == "targeted" or budget is not None
    effective_max_docs = limit if limit is not None else search_cfg.max_docs
    effective_max_chunks = limit * 3 if limit is not None else search_cfg.max_chunks
    score_threshold = search_cfg.score_threshold
    display_limit = effective_max_docs

    # The relevance floor decides abstention, in unified relevance, for every
    # engine (#397). 0 disables it, exactly like score_threshold's own "0 = off".
    floor = min_relevance if min_relevance is not None else search_cfg.min_relevance
    effective_floor = float(floor) if floor else None
    use_prerank = (
        prerank if prerank is not None else getattr(search_cfg, "prerank", False)
    )
    if use_prerank or mode == "targeted":
        rerank_kwargs["min_relevance"] = effective_floor or 0.0
    # Opt-in query-time git options (v2 files collections only). An omitted
    # --git-provenance means "configured default", exactly like --limit/--rerank.
    # Only the requested keys are splatted: the CLI search fakes have fixed
    # signatures, and --changed-since must stay absent unless asked for.
    git_kwargs: Dict[str, Any] = {}
    if changed_since is not None:
        git_kwargs["changed_since"] = changed_since
    if git_provenance is not None:
        git_kwargs["git_provenance"] = git_provenance
    elif search_cfg.git_provenance:
        git_kwargs["git_provenance"] = True
    if git_line_blame is not None:
        git_kwargs["git_line_blame"] = git_line_blame
    elif search_cfg.git_line_blame:
        git_kwargs["git_line_blame"] = True
    if git_rerank is not None:
        git_kwargs["git_rerank"] = git_rerank
    elif search_cfg.git_rerank:
        git_kwargs["git_rerank"] = True
    if freshness:
        # Opt-in advisory: ask the facade for each collection's freshness so
        # the CLI warning and `index inspect` share one verdict and wording.
        git_kwargs["include_freshness"] = True

    limits = effective_limits(
        effective_max_docs, effective_max_chunks, effective_floor, rerank
    )
    if not collections_to_search:
        # A specific collection was named but turned out unsearchable (corrupt
        # manifest / no indexers): that is a failed request, not just "nothing
        # to search" — exit non-zero. Searching ALL collections and finding
        # none searchable is a soft no-op (exit 0) — but with a definition the
        # payload must still name every source it could not answer (#340 R2),
        # because "three sources were meant to be searched" is the answer, not
        # "no searchable collections".
        named_collection_requested = bool(names)
        # `declarations` is the intended scope when a workspace definition
        # decided it; `or ()` keeps ty from narrowing it to None here.
        declared_scope = list(declarations or ())
        unanswered = output.active() and not named_collection_requested
        if unanswered or (
            (declared_scope or bounded) and not named_collection_requested
        ):
            if simple:
                from indexed.mcp.formatting import build_search_payload

                emit_search(
                    build_search_payload(
                        dict(skipped_results),
                        query,
                        sources=declared_scope or None,
                        # No search ran, but the floor still states which
                        # abstention rule the scope would have used — MCP's
                        # twin branch reports it too (the #397 contract).
                        min_relevance=effective_floor,
                        global_fallback=global_fallback,
                        evidence_mode=mode,
                        max_response_bytes=budget,
                    ),
                    collections_path=collections_path,
                    workspace=workspace,
                    limits=limits,
                )
            else:
                console.print(
                    f"[{get_dim_style()}]No searchable collections available[/{get_dim_style()}]"
                )
            return
        if output.active():
            output.fail(
                "collection_unavailable",
                str(skipped_results.get(next(iter(names), ""), {}).get("error", "")),
                "indexed index inspect",
            )
        if simple:
            print_json({"error": "No searchable collections available"})
        else:
            console.print(
                f"[{get_dim_style()}]No searchable collections available[/{get_dim_style()}]"
            )
        if named_collection_requested:
            raise typer.Exit(1)
        return

    # A typo'd --changed-since must fail loud: retrieval deliberately treats an
    # unusable ref (or a collection with no repo behind it) as "skip the
    # filter", which here would silently unfilter. An unresolvable ref is
    # always fatal; a collection that cannot carry the filter is fatal when the
    # user named it, and a per-collection warning (renderers) when searching
    # every collection, so one Jira collection can't veto the whole search.
    if changed_since is not None:
        eligible = [
            name
            for name in collections_to_search
            if getattr(status_by_name[name], "engine_version", "2") != "1"
        ]
        problems = _changed_since_problems(changed_since, collections_path, eligible)
        fatal = [msg for kind, msg in problems if kind == _REF_PROBLEM]
        if not fatal and len(names) == 1:
            fatal = [msg for _kind, msg in problems]
        if fatal:
            if output.active():
                output.fail("usage_error", fatal[0], "indexed index search --help")
            _stop(fatal[0], simple=simple)

    # Search the whole selected scope in ONE call (#205). The rank order is
    # fused ACROSS the collections, so a per-collection loop would fuse three
    # separate orders and then merge them — the opposite of one cross-source
    # ordering. Per-collection outcomes still come back keyed by collection,
    # errors included, so a source that failed is reported, never swallowed.
    results = dict(skipped_results)
    global_fallback = global_fallback and len(names) < 2
    started = time.perf_counter()
    if collections_to_search:
        if workspace and workspace != Path.cwd():
            engine_kwargs["workspace"] = workspace
        scope_configs = [search_configs[name] for name in collections_to_search]
        progress = (
            nullcontext() if simple or is_verbose_mode() else create_phased_progress()
        )
        with progress as phased:
            phase_label = build_search_scope_label(query, collections_to_search)
            if phased is not None:
                phased.start_phase(phase_label)
            results.update(
                svc_search(
                    query,
                    configs=scope_configs,
                    max_docs=effective_max_docs,
                    max_chunks=effective_max_chunks,
                    score_threshold=score_threshold,
                    include_matched_chunks=True,
                    collections_path=collections_path,
                    **engine_kwargs,
                    **rerank_kwargs,
                    **git_kwargs,
                )
            )
            if phased is not None:
                phased.finish_phase(phase_label, transient=True)
    elapsed = time.perf_counter() - started

    # One floor for both renderings: the human list must never show a hit the
    # JSON payload abstained on.
    from indexed.mcp.formatting import apply_relevance_floor, build_search_payload

    # The floor deletes whole documents whose every hit is below the threshold,
    # so judge the cap before it: a capped fetch that loses one document would
    # otherwise lose its note and read as the total (#470).
    capped = quota_filled(results, display_limit)
    floor_outcome = apply_relevance_floor(results, effective_floor)
    results = floor_outcome.results

    # Format and display results
    payload = None
    if simple or bounded:
        payload = build_search_payload(
            results,
            query,
            sources=declarations,
            min_relevance=effective_floor,
            abstained=floor_outcome.abstained,
            suppressed_hits=floor_outcome.rejected_hits,
            suppressed_documents=floor_outcome.rejected_documents,
            top_suppressed_relevance=floor_outcome.top_rejected_relevance,
            global_fallback=global_fallback,
            evidence_mode=mode,
            max_response_bytes=budget,
        )
    if simple and payload is not None:
        emit_search(
            payload,
            collections_path=collections_path,
            workspace=workspace,
            limits=limits,
        )
    else:
        from indexed.config.storage import get_local_root
        from indexed.mcp.formatting import GLOBAL_STORE_SCOPE

        local_store = Path(collections_path) == get_collections_path(
            get_local_root(getattr(cli_ctx, "workspace", None))
        )
        # Raw document ids are store keys, not names: they only ride along when
        # the caller asked for verbose output (#109).
        shown = format_search_results(
            query,
            results,
            limit=display_limit,
            show_content=not no_content and not compact,
            local_store=local_store,
            abstained=floor_outcome.abstained,
            verbose=verbose or is_verbose_mode(),
            capped=capped,
            elapsed=elapsed,
            offer_browse=not interactive and prompts.can_prompt(),
            # Only a collection with hits needs its manifest read for a root.
            source_roots=source_roots(
                collections_path,
                [name for name, found in results.items() if found.get("results")],
            ),
            rerun=rerun_flags(
                {
                    "-c": names,
                    "--compact": compact or None,
                    "--no-content": no_content or None,
                    "--min-relevance": min_relevance,
                    "--rerank": rerank,
                    "--prerank": prerank,
                    "--evidence-mode": evidence_mode,
                    "--max-response-bytes": max_response_bytes,
                    "--changed-since": changed_since,
                    "--git-provenance": git_provenance,
                    "--git-line-blame": git_line_blame,
                    "--git-rerank": git_rerank,
                    "--freshness": freshness or None,
                    "--verbose": verbose or None,
                }
            ),
            evidence_payload=payload,
        )
        if global_fallback and not names:
            print_info(GLOBAL_STORE_SCOPE["note"])
    if not simple and floor_outcome.abstained:
        # The refusal states its cost, not just its verdict: "nothing cleared
        # the floor" hiding an answer one band down reads exactly like an
        # answer that does not exist (docs/spec/eval/abstention-floor-2026-12-02.md).
        best = floor_outcome.top_rejected_relevance
        removed = (
            f"{floor_outcome.rejected_hits} hit"
            f"{'' if floor_outcome.rejected_hits == 1 else 's'} from "
            f"{floor_outcome.rejected_documents} document"
            f"{'' if floor_outcome.rejected_documents == 1 else 's'} "
            "were below it"
        )
        if best is not None:
            # Four decimals, the payload's precision: at two, a 0.4474 best reads
            # "0.45" — the floor it just failed to clear.
            removed = f"{removed} (best {best:.4f})"
        print_info(
            f"No result cleared the relevance floor ({effective_floor:.2f}); "
            f"{removed}. Lower it with --min-relevance "
            "or core.v2.search.min_relevance."
        )

    answered = [name for name in names if name in status_by_name]
    if answered and all(
        getattr(status_by_name[name], "engine_version", "2") == "1" for name in answered
    ):
        output.error(
            "collection_unavailable",
            str(results.get(answered[0], {}).get("error", "")),
            "indexed index create",
        )
        raise typer.Exit(1)

    if interactive:
        from ...search_browser import browse

        browse(
            ctx,
            shown,
            local_store=local_store,
            root_of=lambda name: _browse_root(collections_path, name),
        )


def _browse_root(collections_path: str, name: str) -> str | None:
    """The files source a hit may be opened from; ``None`` for any other."""
    try:
        return _files_base_path(collections_path, name)
    except CoreError, ConfigurationError, OSError, ValueError:
        return None


def __getattr__(name: str):
    """Lazy load heavy dependencies for tests and performance."""
    if name == "svc_search":
        from functools import partial
        from indexed.core.engine import search

        return partial(search, shared=True)
    elif name == "SourceConfig":
        from indexed.core.engine import SourceConfig

        return SourceConfig
    elif name == "status":
        from indexed.core.engine import status

        return status
    elif name == "setup_root_logger":
        from ...utils.logging import setup_root_logger

        return setup_root_logger
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
