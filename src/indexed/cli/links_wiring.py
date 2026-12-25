"""Inject the Git readers into the trail; the one place CLI, MCP and LSP share.

Scope is never resolved here: callers pass the collection names, their store and
the workspace of the request.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from loguru import logger

from indexed.config.checkout_generations import (
    CheckoutRepositoryError,
    is_managed,
    resolve_checkout,
)
from indexed.config.collection_names import internal_collection_name
from indexed.config.developer import get_developer_config
from indexed.core import engine
from indexed.protocols.developer import CheckoutContext
from indexed.protocols.history import Attribution

TrailFor = Callable[[str, int], dict[str, Any] | None]

# (workspace, collection) -> (bindings file identity, checkout root, source folder).
_SOURCES: dict[tuple[Path | None, Path], tuple[tuple[int, int, int], Path, str]] = {}


def _blame(
    context: CheckoutContext, directory: Path, path: str, start: int, end: int
) -> Attribution:
    from indexed.connectors.git_history import read_blame

    try:
        # read_blame names files relative to the collection's source folder.
        name = PurePosixPath(path).relative_to(context.source_path).as_posix()
    except ValueError:
        return Attribution(omissions=["excluded"])
    return read_blame(context, directory / "manifest.json", {name: [(start, end)]})


def build_trail(
    names: Sequence[str],
    collections_path: str,
    workspace: Path | None,
    collection: str,
    path: str,
    start: int,
    end: int,
) -> dict[str, Any]:
    """``indexed.trail/1`` for one-based lines of repository-relative ``path``."""
    from indexed.connectors.git_messages import read_messages

    enabled = get_developer_config().history
    with engine.open_link_stores(names, collections_path, workspace) as scope:
        return engine.trail(
            scope,
            collection,
            path,
            start,
            end,
            blame=_blame if enabled else None,
            messages=read_messages,
        )


def make_trail_for(
    names: Sequence[str], collections_path: str, workspace: Path | None
) -> TrailFor:
    """``trail_for(uri, line)`` for the LSP servers, ``line`` one-based.

    It returns ``None`` when history is disabled or no managed collection in
    ``names`` holds the file.
    """
    scope = tuple(names)

    def trail_for(uri: str, line: int) -> dict[str, Any] | None:
        if line < 1 or not get_developer_config().history:
            return None
        owner = _owner(uri, scope, collections_path, workspace)
        if owner is None:
            return None
        collection, path = owner
        # Another code checkout holds no hop of this trail, and opening one is slow.
        names = tuple(
            name
            for name in scope
            if name == collection or not _is_checkout(Path(collections_path) / name)
        )
        return build_trail(
            names, collections_path, workspace, collection, path, line, line
        )

    return trail_for


def _is_checkout(directory: Path) -> bool:
    try:
        return is_managed(directory)
    except engine.UNREADABLE:
        return False  # left in scope, so that it is reported


def holds_file(uri: str, collections_path: str, workspace: Path | None) -> bool:
    """Whether a managed collection in the store holds the file; reads no manifest."""
    store = Path(collections_path)
    # Lock, recovery and staging entries are store internals, not collections.
    names = (
        sorted(
            p.name
            for p in store.iterdir()
            if p.is_dir() and not internal_collection_name(p.name)
        )
        if store.is_dir()
        else []
    )
    return _owner(uri, names, collections_path, workspace) is not None


def _source(workspace: Path | None, directory: Path) -> tuple[Path, str] | None:
    """Root and source folder of a managed collection, hashed once per index.

    Neither depends on file contents; the lease still checks freshness each time.
    """
    try:
        stat = (directory / ".checkout-index" / "bindings.json").stat()
    except OSError:
        return None
    key = workspace, directory
    identity = stat.st_ino, stat.st_mtime_ns, stat.st_size
    cached = _SOURCES.get(key)
    if cached is not None and cached[0] == identity:
        return cached[1], cached[2]
    context = resolve_checkout(workspace, directory)
    if context is None:
        return None
    _SOURCES[key] = identity, context.root, context.source_path
    return context.root, context.source_path


def _owner(
    uri: str, names: Sequence[str], collections_path: str, workspace: Path | None
) -> tuple[str, str] | None:
    """The managed collection with the deepest source holding the file."""
    parsed = urlsplit(uri)
    if parsed.scheme != "file":
        return None
    local = Path(url2pathname(parsed.path))
    # Resolve the folder only: a symlinked file is excluded, not followed.
    file = local.parent.resolve() / local.name
    best: tuple[int, str, str] | None = None
    for name in names:
        try:
            engine.validate_collection_name(name)
            found = _source(workspace, Path(collections_path) / name)
        except CheckoutRepositoryError:
            continue  # another repository's checkout: not ours, nothing to report
        except engine.UNREADABLE as error:
            logger.warning(f"Collection {name!r} cannot be checked: {error!r}")
            continue
        if found is None:
            continue
        root, source_path = found
        source = root / source_path
        if not file.is_relative_to(source):
            continue
        depth = len(source.parts)
        if best is None or depth > best[0]:
            best = depth, name, file.relative_to(root).as_posix()
    return best[1:] if best else None


__all__ = ["TrailFor", "build_trail", "holds_file", "make_trail_for"]
