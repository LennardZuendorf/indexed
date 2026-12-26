"""Turn a trail target into file lines; the one path CLI and MCP share."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from indexed.cli.links_wiring import build_trail
from indexed.config.checkout_generations import locate_checkout, resolve_checkout
from indexed.config.errors import ConfigurationError, IndexedError
from indexed.core import engine
from indexed.core.errors import CoreV2Error, InvalidReferenceError
from indexed.core.link_remedies import is_local_store, update_advice
from indexed.core.result_identity import strip_control
from indexed.protocols.developer import CheckoutContext
from indexed.protocols.reference import REFERENCE_PREFIX, decode_reference

_FORMS = "Pass a repository-root-relative path:line (one-based) or a search reference."


def trail_scoped(
    workspace: Path,
    collections_path: Path,
    names: Sequence[str],
    collection: str,
    target: str,
    *,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """``indexed.trail/1`` for ``target``; the caller has checked ``collection``.

    ``cwd`` is the caller's directory, only to catch a path spelled from there.
    """
    if target.startswith(REFERENCE_PREFIX):
        path, start, end = _from_reference(
            workspace, collections_path, collection, target
        )
    else:
        path, start = _from_path_line(target)
        end = start
        _check_file(workspace, collections_path / collection, path, start, cwd)
    return build_trail(
        names, str(collections_path), workspace, collection, path, start, end
    )


def _from_path_line(target: str) -> tuple[str, int]:
    path, _, line = target.rpartition(":")
    if not path or not (line.isascii() and line.isdigit()) or int(line) < 1:
        raise ConfigurationError(_FORMS)
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts:
        raise ConfigurationError(_FORMS)
    return pure.as_posix(), int(line)


def _checkout(
    read: Callable[[Path, Path], CheckoutContext | None],
    workspace: Path,
    collection: Path,
) -> CheckoutContext | None:
    try:
        engine.validate_collection_name(collection.name)
        return read(workspace, collection)
    except IndexedError, CoreV2Error, OSError, ValueError:
        return None  # the walk names an unreadable collection


def _check_file(
    workspace: Path, collection: Path, path: str, line: int, cwd: Path | None
) -> None:
    """Refuse a path that is not a root file, or that means another one here."""
    # Only the root is needed here, so the source is not hashed.
    context = _checkout(locate_checkout, workspace, collection)
    if context is None:
        return

    def real(base: Path) -> Path:
        # Resolve the folder only: a symlinked file is excluded, not followed.
        return (base / path).parent.resolve() / PurePosixPath(path).name

    named = real(context.root)
    if cwd is not None:
        local = real(cwd)
        if local != named and local.is_file() and local.is_relative_to(context.root):
            spelled = local.relative_to(context.root).as_posix()
            raise ConfigurationError(
                strip_control(
                    f"Paths are repository-root-relative; pass {spelled}:{line}."
                )
            )
    if not named.is_file():
        raise ConfigurationError(
            strip_control(f"No such file under the repository root: {path}")
        )


def _from_reference(
    workspace: Path, collections_path: Path, collection: str, reference: str
) -> tuple[str, int, int]:
    try:
        found = decode_reference(reference)
    except ValueError as exc:
        raise InvalidReferenceError(reference, str(exc)) from exc
    if found.collection != collection:
        raise ConfigurationError("The reference belongs to another collection.")
    context = _checkout(resolve_checkout, workspace, collections_path / collection)
    if context is not None and context.freshness != "active":
        local = is_local_store(str(collections_path), workspace)
        advice = update_advice(collection, local=local)
        raise ConfigurationError(f"The index is behind the checkout; {advice}.")
    payload = engine.expand(
        reference,
        before=0,
        after=0,
        collections_path=str(collections_path),
        workspace=workspace,
    )
    # The locator is already one-based and names the file in this checkout.
    locator = next(c for c in payload["chunks"] if c["role"] == "match")["locator"]
    if locator["kind"] != "line_span":
        raise ConfigurationError("This result has no line numbers; pass path:line.")
    path = Path(locator["path"])
    if path.is_absolute():
        inside = context is not None and path.is_relative_to(context.root)
        # An unmanaged source has no repository root to be relative to.
        path = path.relative_to(context.root) if inside else Path(path.name)
    return path.as_posix(), locator["start_line"], locator["end_line"]


__all__ = ["trail_scoped"]
