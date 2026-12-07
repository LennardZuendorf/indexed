"""Search command for querying collections.

Thin command: parses args, resolves collections, runs the core search service,
and delegates all result rendering to ``search_render`` (thin command, fat
services — issue #119).
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import typer
from rich.markup import escape

from ...search_sources import declare_sources, scope_of
from ...utils.logging import is_verbose_mode
from ...utils.simple_output import is_simple_output, print_json
from ...utils.console import console
from ...utils.context_managers import NoOpContext
from ...utils.progress_bar import (
    build_search_scope_label,
    create_phased_progress,
)
from ...utils.components.theme import (
    get_heading_style,
    get_accent_style,
    get_dim_style,
)
from ...utils.components import print_error, print_info
from ...errors import exit_code_for, format_cli_error, mcp_error_envelope
from indexed.core.errors import EmptyQueryError
from .search_render import format_search_results, format_search_results_compact

app = typer.Typer(help="Search collections")


def _load_search_config():
    """Load ``[core.v1.search]`` so the CLI honors the same
    max_docs/max_chunks/score_threshold as MCP (foundation/6 E12 — the CLI
    used to hardcode from ``--limit`` only, so CLI and MCP disagreed on the
    same query). Falls back to model defaults when the section isn't
    registered/set, mirroring ``mcp/server.py::_get_config``.

    No defensive re-register needed here: ``resolve_collections_context``
    (already called earlier in this command) now re-registers app config
    itself right after resolving/resetting the singleton, so the specs are
    guaranteed to be present by the time this binds (foundation/6d root-cause
    fix — see ``runtime.py``).
    """
    from indexed.core.facade_config import CoreV1SearchConfig
    from indexed.config import get_config

    try:
        provider = get_config().bind()
        return provider.get(CoreV1SearchConfig)
    except Exception:
        return CoreV1SearchConfig()


def _files_base_path(collections_path: str, name: str) -> str | None:
    """A v2 files collection's reader ``basePath``, or None (unreadable/other source).

    Read straight off the manifest so the CLI needs no core import — the same
    block the v2 retrieval path resolves its repo from.
    """
    try:
        raw = json.loads(
            (Path(collections_path) / name / "manifest.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError):
        return None
    reader = raw.get("reader")
    if not isinstance(reader, dict):
        return None
    if reader.get("type") not in {"localFiles", "files"}:
        return None
    base = reader.get("basePath")
    return base if isinstance(base, str) and base else None


# ``_changed_since_problems`` kinds: a "ref" problem is a broken request (the ref
# does not resolve) and always fails; a "shape" problem is a collection that
# cannot carry the filter at all — fatal when the user named that collection,
# a per-collection warning (the renderers') when searching everything.
_REF_PROBLEM = "ref"
_SHAPE_PROBLEM = "shape"


def _engine_of(collections_path: str, name: str) -> str | None:
    """The collection's engine marker ("1"/"2"), or None when it can't be read."""
    from indexed.core.errors import UnknownEngineVersionError
    from indexed.core.versioning import detect_engine_version

    try:
        return detect_engine_version(Path(collections_path) / name)
    except (ValueError, UnknownEngineVersionError):
        return None


def _changed_since_problems(
    ref: str, collections_path: str, names: list[str]
) -> list[tuple[str, str]]:
    """``(kind, message)`` for every searched collection that cannot honour ``ref``.

    Up-front validation: a typo'd ref — or a files collection with no git repo
    behind it — must fail loud, never render as "everything changed" /
    "nothing changed" (``changed_paths`` returns None and retrieval then skips
    the filter). What stays a warning is the heterogeneous "search everything"
    case, where a Jira or v1 collection would otherwise veto the whole search.
    """
    from indexed.utils import git_meta

    problems: list[tuple[str, str]] = []
    for name in names:
        base_path = _files_base_path(collections_path, name)
        if base_path is None:
            problems.append(
                (
                    _SHAPE_PROBLEM,
                    f"--changed-since '{ref}' cannot be applied: collection "
                    f"'{name}' has no files reader",
                )
            )
            continue
        if _engine_of(collections_path, name) != "2":
            problems.append(
                (
                    _SHAPE_PROBLEM,
                    f"--changed-since '{ref}' cannot be applied: collection "
                    f"'{name}' uses the v1 engine (git filtering is v2-only)",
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


@app.command()
def search(
    ctx: typer.Context,
    query: str = typer.Argument(..., help="Search query"),
    collection: str = typer.Option(
        None, "--collection", "-c", help="Collection name to search"
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        "-l",
        help=(
            "Number of results per collection (default: configured "
            "core.v1.search.max_docs)"
        ),
    ),
    min_relevance: Optional[float] = typer.Option(
        None,
        "--min-relevance",
        help=(
            "Minimum unified relevance (0-1) for a hit to be kept; 0 shows the "
            "nearest anyway. Default: core.v1.search.min_relevance (0.45, "
            "measured on a real corpus)."
        ),
    ),
    rerank: Optional[bool] = typer.Option(
        None,
        "--rerank/--no-rerank",
        # Config key written UNBRACKETED, exactly like --limit's
        # `core.v1.search.max_docs` above: Rich parses `[core.v2.rerank]` as a
        # markup tag and silently drops it from the rendered --help, taking the
        # one fact this help text exists to convey with it.
        help=(
            "Rerank results with a cross-encoder (v2 collections only; "
            "overrides core.v2.rerank for this search)."
        ),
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
            "(v2 files collections; overrides core.v1.search.git_provenance)"
        ),
    ),
    git_line_blame: Optional[bool] = typer.Option(
        None,
        "--git-line-blame/--no-git-line-blame",
        help=(
            "Attribute each matched chunk to the commit that last touched its "
            "own lines, for chunks that record a line span (v2 files "
            "collections; overrides core.v1.search.git_line_blame)"
        ),
    ),
    git_rerank: Optional[bool] = typer.Option(
        None,
        "--git-rerank/--no-git-rerank",
        help=(
            "Re-rank results by git recency, churn and author signals (v2 files "
            "collections; overrides core.v1.search.git_rerank)"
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
        indexed search "API docs" --compact           # Compact list view
        indexed search "error handling" --no-content  # Hide content previews
        indexed search "rerank" --json                # Machine payload (indexed.search/1)
    """
    # Use module-level lazy-loaded services (supports mocking in tests)
    from . import search as this_module

    if min_relevance is not None and not 0.0 <= min_relevance <= 1.0:
        raise typer.BadParameter("--min-relevance must be between 0 and 1")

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
        if simple:
            print_json(mcp_error_envelope(exc))
        else:
            print_error(format_cli_error(exc))
        raise typer.Exit(exit_code_for(exc))

    from indexed.cli.composition import resolve_collections_context

    mode_override = ctx.obj.get("mode_override") if ctx.obj else None
    cli_ctx = resolve_collections_context(
        mode_override=mode_override, strict_selection=False
    )
    collections_path = str(cli_ctx.collections_path)
    selection = getattr(cli_ctx, "selection", None)

    # Notices the resolver produced (deprecated pointer, ignored --local) belong
    # to whoever owns the output stream: plain text on stderr under --json /
    # --simple-output, where stdout is a parseable envelope.
    for notice in getattr(cli_ctx, "warnings", ()):
        if simple:
            typer.echo(notice, err=True)
        else:
            print_info(notice)

    # An explicit --engine on an existing-collection op is passed through so the
    # facade raises EngineMismatchError on a wrong engine (R2). Omit when unset
    # so the facade infers from each collection (default v1 behavior unchanged).
    engine_flag = ctx.obj.get("engine") if ctx.obj else None
    engine_kwargs = {"engine": engine_flag} if engine_flag is not None else {}

    # --rerank/--no-rerank overrides [core.v2.rerank] enabled for this one
    # search (v2 only); omitted (None, the default) means "use the
    # configured default" — same None-means-config-default idiom as --limit.
    rerank_kwargs = {"rerank": rerank} if rerank is not None else {}

    # Display storage mode indicator (not in verbose/simple mode, to keep logs clean)
    if not is_verbose_mode() and not simple:
        from ...utils.storage_info import display_storage_mode_for_command

        # Search is the one command that degrades past a vanished selected
        # collection (the payload names it per source) — #340 R4.
        display_storage_mode_for_command(console, strict_selection=False)

    # Determine collections to search
    skipped_results: Dict[str, Dict[str, str]] = {}
    declarations: Optional[List[Dict[str, Any]]] = None
    if collection is None:
        # Search all collections — or, with a definition, the ones it selects.
        # A selected collection the store no longer serves does NOT abort the
        # query (#340 R4): it was never searched, so the payload must say so per
        # source while the others still answer. It stays out of `collections`.
        all_statuses = status_svc(collections_path=collections_path)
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
            if simple:
                print_json({"error": "No collections found"})
                return
            console.print(
                f"\n[{get_dim_style()}]No collections found to search[/{get_dim_style()}]"
            )
            console.print(
                f"[{get_dim_style()}]Get started: indexed index create [source][/{get_dim_style()}]"
            )
            return

        collections_to_search = [s.name for s in all_statuses]
        if not simple and collections_to_search:
            # `query` is user input — escape before entering markup, the
            # surrounding style tags are ours (foundation/6c bug E2).
            console.print(
                f'\n[{get_heading_style()}]Searching for [{get_accent_style()}]"{escape(query)}"[/{get_accent_style()}] in {len(collections_to_search)} Collections:[/{get_heading_style()}]'
            )
    else:
        declarations = None
        # Search specific collection
        statuses = status_svc([collection], collections_path=collections_path)
        if not statuses:
            if simple:
                # Simple/JSON output is a machine-readable envelope: report the
                # error as data (like the "no collections at all" branch above)
                # — but a JSON error body must still exit non-zero, never 0
                # (foundation/6 E1: never a traceback, never a silent success).
                print_json({"error": f"Collection '{collection}' not found"})
                raise typer.Exit(1)
            print_error(f"Collection '{collection}' not found")
            raise typer.Exit(1)

        collections_to_search = [collection]
        if selection is not None and collection not in selection:
            # R5: the definition is a default scope, not an access boundary. An
            # explicit --collection outside it still runs, but never silently.
            notice = (
                f"Collection '{collection}' is outside the workspace selection in "
                f"'{selection.path}'; searching it anyway."
            )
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
    status_by_name = {
        s.name: s for s in (all_statuses if collection is None else statuses)
    }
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
        source_type = getattr(coll_status, "source_type", None) or "localFiles"
        search_configs[coll_name] = source_config_class(
            name=coll_name,
            type=source_type,
            base_url_or_path="",
            indexer=coll_status.indexers[0],
        )

    collections_to_search = [c for c in collections_to_search if c in search_configs]

    # Resolve effective search limits: an explicit --limit always wins (and
    # keeps the historical max_chunks = limit * 3 ratio); otherwise fall back
    # to the registered [core.v1.search] section so CLI and MCP agree on the
    # same query (foundation/6 E12). Both are OUTPUT caps: the hybrid fusion
    # pool is the scope (core/v2/retrieval.py::_fusion_depth), so the fused
    # relevance and the abstention verdict cannot move with the number of results
    # asked for (the reranker's own candidate window is a separate policy).
    search_cfg = _load_search_config()
    effective_max_docs = limit if limit is not None else search_cfg.max_docs
    effective_max_chunks = limit * 3 if limit is not None else search_cfg.max_chunks
    score_threshold = search_cfg.score_threshold
    display_limit = effective_max_docs

    # The relevance floor decides abstention, in unified relevance, for every
    # engine (#397). 0 disables it, exactly like score_threshold's own "0 = off".
    floor = min_relevance if min_relevance is not None else search_cfg.min_relevance
    effective_floor = float(floor) if floor else None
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

    if not collections_to_search:
        # A specific collection was named but turned out unsearchable (corrupt
        # manifest / no indexers): that is a failed request, not just "nothing
        # to search" — exit non-zero. Searching ALL collections and finding
        # none searchable is a soft no-op (exit 0) — but with a definition the
        # payload must still name every source it could not answer (#340 R2),
        # because "three sources were meant to be searched" is the answer, not
        # "no searchable collections".
        named_collection_requested = collection is not None
        # `declarations` is the intended scope when a workspace definition
        # decided it; `or ()` keeps ty from narrowing it to None here.
        declared_scope = list(declarations or ())
        if declared_scope:
            if simple:
                from indexed.mcp.formatting import build_search_payload

                print_json(
                    build_search_payload(
                        dict(skipped_results),
                        query,
                        sources=declared_scope,
                        # No search ran, but the floor still states which
                        # abstention rule the scope would have used — MCP's
                        # twin branch reports it too (the #397 contract).
                        min_relevance=effective_floor,
                    )
                )
            else:
                console.print(
                    f"[{get_dim_style()}]No searchable collections available[/{get_dim_style()}]"
                )
            return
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
        problems = _changed_since_problems(
            changed_since, collections_path, collections_to_search
        )
        fatal = [msg for kind, msg in problems if kind == _REF_PROBLEM]
        if not fatal and collection is not None:
            fatal = [msg for _kind, msg in problems]
        if fatal:
            if simple:
                print_json({"error": fatal[0]})
            else:
                print_error(fatal[0])
            raise typer.Exit(1)

    # --rerank was explicitly requested but reranking is v2-only: if none of
    # the collections actually being searched are v2, the flag would
    # otherwise silently no-op. Resolved per-collection via the same
    # manifest-only detection the engine facade routes on (R2). The notice is
    # never a silent no-op on ANY surface, but the stream differs:
    # --simple-output's stdout is a JSON envelope (simple_output.py's
    # contract), so there the one-liner goes to stderr — plain text, not the
    # Rich panel, and not the stdout-bound `console` — leaving stdout
    # byte-for-byte parseable by json.loads().
    if rerank is True:
        from indexed.core.errors import UnknownEngineVersionError
        from indexed.core.versioning import detect_engine_version

        def _is_v2(coll_name: str) -> bool:
            try:
                return detect_engine_version(Path(collections_path) / coll_name) == "2"
            except (ValueError, UnknownEngineVersionError):
                return False

        if not any(_is_v2(name) for name in collections_to_search):
            notice = (
                "--rerank has no effect: reranking is v2-only, and no "
                "searched collection uses the v2 engine."
            )
            if simple:
                typer.echo(notice, err=True)
            else:
                print_info(notice)

    # Search the whole selected scope in ONE call (#205). The rank order is
    # fused ACROSS the collections, so a per-collection loop would fuse three
    # separate orders and then merge them — the opposite of one cross-source
    # ordering. Per-collection outcomes still come back keyed by collection,
    # errors included, so a source that failed is reported, never swallowed.
    results = dict(skipped_results)
    if collections_to_search:
        scope_configs = [search_configs[name] for name in collections_to_search]
        if simple or is_verbose_mode():
            # Simple output / verbose mode: no progress display
            with NoOpContext():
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
        else:
            # Normal mode: one phase for the scope (consistent with Create/Update).
            # No section title: the phase label carries the collection scope and
            # the query, so the plain (non-Rich) path — which ignores the title —
            # keeps it too.
            with create_phased_progress() as phased:
                phase_label = build_search_scope_label(query, collections_to_search)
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
                phased.finish_phase(phase_label)

    # One floor for both renderings: the human list must never show a hit the
    # JSON payload abstained on.
    from indexed.mcp.formatting import apply_relevance_floor

    floor_outcome = apply_relevance_floor(results, effective_floor)
    results = floor_outcome.results

    # Format and display results
    if simple:
        from indexed.mcp.formatting import build_search_payload

        print_json(
            build_search_payload(
                results,
                query,
                sources=declarations,
                min_relevance=effective_floor,
                abstained=floor_outcome.abstained,
                suppressed_hits=floor_outcome.rejected_hits,
                suppressed_documents=floor_outcome.rejected_documents,
                top_suppressed_relevance=floor_outcome.top_rejected_relevance,
            )
        )
    elif compact:
        format_search_results_compact(query, results, limit=display_limit)
    else:
        # Raw document ids are store keys, not names: they only ride along when
        # the caller asked for verbose output (#109).
        format_search_results(
            query,
            results,
            limit=display_limit,
            show_content=not no_content,
            verbose=verbose or is_verbose_mode(),
        )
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
            "or core.v1.search.min_relevance."
        )


def __getattr__(name: str):
    """Lazy load heavy dependencies for tests and performance."""
    if name == "svc_search":
        from indexed.core.engine import search

        return search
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
