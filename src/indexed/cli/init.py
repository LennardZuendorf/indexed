"""`indexed init` — one-time setup command.

Downloads embedding models into the HuggingFace cache, creates the Indexed
data directory structure, and validates configuration.
Idempotent — safe to run multiple times.
"""

from pathlib import Path
from typing import Optional

import typer
from rich.text import Text

from indexed.cli import output
from indexed.cli.init_definition import check_writable, write_requested
from indexed.cli.init_setup import offer_setup
from indexed.cli.init_sources import SourcesOutcome, build_sources
from indexed.cli.utils.banner import print_indexed_banner, should_print_banner
from indexed.cli.utils.components import (
    get_dim_style,
    get_label_style,
    print_success,
    print_warning,
)
from indexed.cli.utils.components.theme import locator_heading
from indexed.cli.utils.console import console, render_user_text
from indexed.cli.utils.progress_bar import create_phased_progress
from indexed.cli.utils.simple_output import is_simple_output, print_json
from indexed.cli.utils.storage_info import (
    get_context_mode_override,
    get_context_value,
    print_resolved_storage_mode,
    report_selection_notices,
)


def init(
    model: Optional[str] = typer.Option(
        None,
        "--model",
        "-m",
        help="Model to download instead of the configured one; declared sources are "
        "built with the configured model.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force re-download even if model is already cached.",
    ),
    skip_model: bool = typer.Option(
        False,
        "--skip-model",
        help="Skip model download (only create directories and validate config).",
    ),
    skip_sources: bool = typer.Option(
        False,
        "--skip-sources",
        help="Do not build the sources declared in indexed.toml.",
    ),
    write_definition: bool = typer.Option(
        False,
        "--write-definition",
        help="Create indexed.toml at the Git root without asking, with this "
        "repository's files as a source. An existing file is left alone.",
    ),
    rebuild_changed: bool = typer.Option(
        False,
        "--rebuild-changed",
        help="Rebuild declared sources whose declaration changed.",
    ),
    trust_host: Optional[list[str]] = typer.Option(
        None,
        "--trust-host",
        metavar="HOST",
        help="Let declared sources send your token to this host: a host name "
        "(https), host:port, or a full http(s) URL. Repeatable.",
    ),
) -> None:
    """Initialize Indexed: prepare the model and build the declared sources.

    Run this once after installation, and in each repository. Where no
    indexed.toml applies, a terminal run offers to set one up: existing
    collections and new sources. Safe to run again: it builds only what is missing.

    \b
    Examples:
        indexed init                              # Standard setup
        indexed init --model all-mpnet-base-v2    # Use a different model
        indexed init --force                      # Re-download model
        indexed init --skip-model                 # No model download
        indexed init --skip-sources               # Model and directories only
        indexed init --write-definition           # Create indexed.toml and build it
        indexed init --trust-host wiki.corp.com   # Approve a self-hosted source
    """
    trusted = _trusted_origins(trust_host or [])
    if write_definition:
        check_writable(Path.cwd())
    simple = is_simple_output()
    was_quiet = console.quiet
    # Stdout carries one JSON object under --simple-output.
    console.quiet = was_quiet or simple
    try:
        outcome = _run(
            model,
            force,
            skip_model,
            skip_sources,
            rebuild_changed,
            trusted,
            write_definition,
        )
    finally:
        console.quiet = was_quiet
    if output.active():
        for source in outcome.sources:
            if source.result == "failed":
                output.error(
                    "source_failed",
                    output.clean_external(f"{source.name}: {source.detail}"),
                    f"indexed index create {source.type}",
                )
        output.data().update(outcome.payload())
    elif simple:
        print_json(outcome.payload())
    if outcome.failed:
        raise typer.Exit(1)


def _trusted_origins(values: list[str]) -> set[str]:
    from indexed.config.trusted_hosts import parse_trust_host

    try:
        return {parse_trust_host(value) for value in values}
    except ValueError:  # the value may hold a password, so it is not repeated
        raise typer.BadParameter(
            "expected host[:port] or http(s)://host[:port]",
            param_hint="'--trust-host'",
        ) from None


def _run(
    model: Optional[str],
    force: bool,
    skip_model: bool,
    skip_sources: bool,
    rebuild_changed: bool,
    trusted: set[str],
    write_definition: bool,
) -> SourcesOutcome:
    from indexed.core.facade_config import (
        DEFAULT_MODEL,
        ensure_model,
        ensure_onnx_export,
        get_cache_info,
        is_model_cached,
    )
    from indexed.config import ensure_storage_dirs, get_global_root
    from indexed.cli.composition import resolve_collections_context

    if get_context_value("first_init") and should_print_banner(
        json_mode=is_simple_output()
    ):
        print_indexed_banner()

    mode = get_context_mode_override()
    # A declared source that is not built yet is this command's work, not an error.
    context = resolve_collections_context(mode_override=mode, strict_selection=False)
    if not is_simple_output():
        print_resolved_storage_mode(console, context, mode_override=mode)
    report_selection_notices(context, include_unresolved=False)
    root = get_global_root()
    # A remote provider has no local model to prepare.
    provider = context.config_service.get("core.v2.embedding.provider")
    if model is None and provider not in (None, "local"):
        skip_model = True
    model_name = model or DEFAULT_MODEL
    if not skip_model and model is None:
        configured = context.config_service.get("core.v2.embedding.model_name")
        if isinstance(configured, str) and configured:
            model_name = configured

    output.set_store(context, include_unresolved=False)
    model_report = {"name": model_name, "action": "skipped"}
    output.set_data(
        {
            "paths": {
                "root": str(root),
                "collections": str(context.collections_path),
            },
            "model": model_report,
        }
    )

    with create_phased_progress(
        title=locator_heading("Initializing Indexed")
    ) as progress:
        progress.start_phase("Preparing data directories")
        ensure_storage_dirs(root)
        _reconcile_checkouts()
        progress.finish_phase("Preparing data directories")

        if skip_model:
            progress.log("Model download skipped (--skip-model)")
        elif is_model_cached(model_name) and not force:
            model_report["action"] = "cached"
            progress.log(f"Model {model_name} already cached")
            phase_name = "Checking ONNX model export"
            progress.start_phase(phase_name)
            if ensure_onnx_export(model_name):
                progress.finish_phase(phase_name)
            else:
                progress.finish_phase(phase_name, transient=True)
                print_warning("ONNX model export unavailable")
        else:
            action = "Re-downloading" if force else "Downloading"
            phase_name = f"{action} model {model_name}"
            progress.start_phase(phase_name)
            ensure_model(model_name, force=force)
            model_report["action"] = "downloaded"
            progress.finish_phase(phase_name, transient=True)
            print_success(f"Model {model_name} downloaded")

    # --skip-sources asks nothing; the flag still writes.
    if write_definition:
        written = write_requested(Path.cwd())
    else:
        written = (
            context.selection is None
            and not skip_sources
            and offer_setup(Path.cwd(), context)
        )
    if written:
        before = context.collections_path
        context = resolve_collections_context(
            mode_override=mode, strict_selection=False
        )
        output.set_store(context, include_unresolved=False)
        # A definition moves this repository to the global store.
        if context.collections_path != before:
            if not is_simple_output():
                print_resolved_storage_mode(console, context, mode_override=mode)
            report_selection_notices(context, include_unresolved=False)

    outcome = build_sources(
        context,
        rebuild_changed=rebuild_changed,
        skip=skip_sources,
        trust_hosts=trusted,
    )
    for entry in getattr(context.selection, "unresolved", ()):
        if entry.name in outcome.missing:
            output.warn("collection_unavailable", str(entry.reason))

    if not skip_model:
        from indexed.core.engine import start_runtime

        start_runtime(str(context.collections_path), model=model_name)

    if outcome.failed:
        console.print()
        print_warning(
            "Setup finished, but not every declared source was built. "
            "Fix the causes above and run `indexed init` again."
        )
        return outcome

    # Summary
    info = get_cache_info()
    label = get_label_style()
    dim = get_dim_style()

    console.print()
    print_success("Setup complete")
    console.print(render_user_text(f"  {root}"), soft_wrap=True)
    console.print()

    # Model name / cache dir are content-derived (HF model id, filesystem
    # path) — rendered as literal Text, never markup-parsed. The surrounding
    # label/dim styling is the app's own intentional markup and stays as-is.
    if info["models"]:
        for m in info["models"]:
            backend = "onnx" if m.get("onnx_export") else "torch (no ONNX export)"
            console.print(
                Text.assemble(
                    Text.from_markup(f"  [{label}]{'Model':<10}[/{label}]"),
                    render_user_text(m["name"]),
                    Text.from_markup(f"  [{dim}]{m['size_mb']} MB[/{dim}]"),
                    Text.from_markup(f"  [{dim}]{backend}[/{dim}]"),
                )
            )
    console.print(
        Text.assemble(
            Text.from_markup(f"  [{label}]{'Cache':<10}[/{label}]"),
            render_user_text(info["cache_dir"], style=dim),
        )
    )

    console.print()
    console.print(f"[{dim}]Next steps:[/{dim}]")
    if outcome.definition is None:
        console.print("  indexed index create files --collection my-docs")
        console.print('  indexed index search "your query"')
    else:
        console.print('  indexed index search "your query"')
        console.print("  indexed index update        # refresh what is built")
    console.print("  indexed mcp run")
    return outcome


def _reconcile_checkouts() -> None:
    from pathlib import Path

    from indexed.cli.composition import resolve_collections_context
    from indexed.config.checkout_generations import is_managed, reconcile
    from indexed.config.errors import ConfigurationError
    from indexed.config.workspace_selection import find_git_root

    workspace = Path.cwd()
    if not find_git_root(workspace):
        return
    context = resolve_collections_context(strict_selection=False)
    base = context.collections_path
    if not base.is_dir():
        return
    for collection in base.iterdir():
        if collection.is_symlink() or not collection.is_dir():
            continue
        try:
            if is_managed(collection):
                reconcile(workspace, collection)
        except (ConfigurationError, OSError) as exc:
            print_warning(f"Checkout cleanup deferred: {exc}")
