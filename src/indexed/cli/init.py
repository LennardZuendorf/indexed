"""`indexed init` — one-time setup command.

Downloads embedding models into the HuggingFace cache, creates the Indexed
data directory structure, and validates configuration.
Idempotent — safe to run multiple times.
"""

from typing import Optional

import typer
from rich.text import Text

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
from indexed.cli.utils.simple_output import is_simple_output
from indexed.cli.utils.storage_info import (
    get_context_mode_override,
    get_context_value,
    print_resolved_storage_mode,
)


def init(
    model: Optional[str] = typer.Option(
        None,
        "--model",
        "-m",
        help="Override the configured embedding model (default: all-MiniLM-L6-v2).",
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
) -> None:
    """Initialize Indexed: download models, create directories, validate config.

    Run this once after installation to set everything up.
    Safe to run again to verify or repair your setup.

    \b
    Examples:
        indexed init                              # Standard setup
        indexed init --model all-mpnet-base-v2    # Use a different model
        indexed init --force                      # Re-download model
        indexed init --skip-model                 # Directories only
    """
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
    context = resolve_collections_context(mode_override=mode)
    print_resolved_storage_mode(console, context, mode_override=mode)
    root = get_global_root()
    model_name = model or DEFAULT_MODEL
    if not skip_model and model is None:
        configured = context.config_service.get("core.v2.embedding.model_name")
        if isinstance(configured, str) and configured:
            model_name = configured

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
            progress.finish_phase(phase_name, transient=True)
            print_success(f"Model {model_name} downloaded")

    if not skip_model:
        from indexed.core.engine import start_runtime

        start_runtime(str(context.collections_path), model=model_name)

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
    console.print("  indexed index create files --collection my-docs")
    console.print('  indexed index search "your query"')
    console.print("  indexed mcp run")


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
