"""Publish files and history together through the public engine facade."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any, Callable

from indexed.config.checkout_generations import (
    CheckoutSnapshot,
    generation_directory,
    initialize_checkout,
    is_managed,
    lease_checkout,
    reconcile,
    refresh_checkout,
    resolve_checkout,
)
from indexed.config.errors import ConfigurationError
from indexed.config.workspace_selection import find_git_root
from indexed.protocols.developer import CheckoutContext
from indexed.protocols.models import Manifest, SourceConfig


def checkout_enabled(ctx: Any, source: SourceConfig, explicit: bool) -> bool:
    if source.type != "localFiles":
        return False
    if explicit:
        return True
    selection = getattr(ctx, "selection", None)
    if selection is None or source.name not in selection.scope:
        return False
    root = find_git_root(selection.root)
    path = Path(source.base_url_or_path).resolve()
    return root is not None and path.is_dir() and find_git_root(path) == root


def create_checkout(
    configs: list[SourceConfig],
    *,
    collections_path: str,
    create: Callable[..., None],
    **kwargs: Any,
) -> None:
    from indexed.cli.composition import build_checkout_history

    (source,) = configs
    path = Path(source.base_url_or_path).expanduser().resolve()
    collection = Path(collections_path) / source.name
    if collection.exists() or collection.is_symlink():
        raise ConfigurationError(
            "Use index update for a managed collection or choose a new name."
        )
    collection.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=collection.parent, prefix=".checkout-") as tmp:
        staged = Path(tmp) / collection.name
        staged.mkdir()
        details = kwargs["connector_factory"](source).reader.get_reader_details()
        manifest = staged / "manifest.json"
        manifest.write_text(json.dumps({"reader": details}))

        def build(ctx: CheckoutContext, target: Path, previous: Path | None) -> dict:
            create(configs, collections_path=str(target.parent), **kwargs)
            return build_checkout_history(ctx, target, previous)

        initialize_checkout(path, staged, build)
        # Recovery expects the logical collection to retain a complete v2 store.
        with lease_checkout(path, staged) as (active, _):
            from indexed.core.engine import initialize_logical_storage, publish_new

            shutil.copy2(active / "manifest.json", manifest)
            initialize_logical_storage(staged)
        publish_new(staged, collection)


def update_checkout(
    cmd: Any,
    source: SourceConfig,
    collection: Path,
    wiring: dict[str, Any],
    progress: Any = None,
    *,
    workspace: Path | None = None,
    expected: CheckoutSnapshot | None = None,
    active: Callable[[], bool] = lambda: True,
) -> bool:
    if expected is None and not is_managed(collection):
        if progress is not None:
            wiring = {**wiring, "phased_progress": progress}
        cmd.update_service([source], **wiring)
        return True

    from indexed.cli.composition import build_checkout_history
    from indexed.core.engine import create, update

    def build(ctx: CheckoutContext, target: Path, previous: Path | None) -> dict:
        raw = json.loads((collection / "manifest.json").read_bytes())
        if raw["reader"].get("type") != "localFiles":
            raise ConfigurationError("Managed checkout requires a local files reader")
        raw["reader"]["basePath"] = str(ctx.root / ctx.source_path)
        if (
            previous is not None
            and raw["reader"]
            != json.loads((previous / "manifest.json").read_bytes())["reader"]
        ):
            previous = None
        if previous is not None:
            for name in ("manifest.json", "state.json"):
                if (previous / name).is_file():
                    target.mkdir(exist_ok=True)
                    shutil.copy2(previous / name, target / name)
            shutil.copytree(previous / "storage", target / "storage")
            update_service = update if cmd is None else cmd.update_service
            update_service(
                [source],
                collections_path=str(target.parent),
                phased_progress=progress,
                **wiring,
            )
        else:
            manifest = Manifest.from_disk({**raw, "indexers": []})
            run = wiring["manifest_factory"](manifest, str(target))
            create(
                [source],
                # The current config must not move an existing index elsewhere.
                rebuild_of=collection,
                connector_factory=lambda _: run,
                collections_path=str(target.parent),
                phased_progress=progress,
            )
            if run.post_run:
                run.post_run()
        return build_checkout_history(ctx, target, previous)

    root = workspace or Path.cwd()
    if not refresh_checkout(root, collection, build, expected=expected, active=active):
        return False
    reconcile(root, collection)
    return True


def inspect_active(cmd: Any, name: str, collections_path: str) -> list:
    collection = Path(collections_path) / name
    if is_managed(collection):
        with lease_checkout(None, collection) as (directory, _):
            return cmd.inspect([name], collections_path=str(directory.parent))
    return cmd.inspect([name], collections_path=collections_path)


def inspect_bound(
    inspect: Callable[..., list],
    name: str,
    collections_path: str,
    workspace: Path | None = None,
) -> list:
    """``inspect`` what this checkout has indexed, current or stale."""
    collection = Path(collections_path) / name
    try:
        if not is_managed(collection):
            return inspect([name], collections_path=collections_path)
        ctx = resolve_checkout(workspace, collection)
        if ctx is not None and ctx.generation:
            directory = generation_directory(collection, ctx.generation)
            # No rows means an unreadable manifest: the update reports it.
            return inspect([name], collections_path=str(directory.parent)) or inspect(
                [name], collections_path=collections_path
            )
    except ConfigurationError, OSError:
        # The update that follows reports why the checkout is unusable.
        return inspect([name], collections_path=collections_path)
    # Nothing is indexed for this checkout yet.
    return [
        replace(row, number_of_documents=0, number_of_chunks=0)
        for row in inspect([name], collections_path=collections_path)
    ]
