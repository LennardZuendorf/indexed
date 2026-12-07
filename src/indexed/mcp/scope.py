"""Per-request workspace scope for the MCP server (#345).

One long-lived server serves many clients, each in its own repository, so scope
belongs to the request. It is resolved from the first source that can name one,
in this order:

1. ``indexed mcp run --workspace <path>`` — an explicit, process-wide choice.
2. ``INDEXED_WORKSPACE`` in the server's environment — what
   ``indexed install <host>`` writes into the entry it creates, so a host that
   was installed needs no further configuration.
3. MCP **roots** (``roots/list``) — the per-request source, preferred whenever
   the client answers. A client that advertises the capability but never
   answers is waited for only ``ROOTS_TIMEOUT_SECONDS`` and then treated as
   silent; a hang is the one failure a user cannot even report.
4. The nearest ``indexed.toml`` at or above the server's working directory —
   the same discovery and resolver the CLI and the LSP use.
5. ``NoRequestScopeError`` naming what is missing and the one-line fix.

The server never guesses *which* repository a request belongs to. No source, a
definition that cannot be found where a source points, or two definitions that
disagree is a named error, not an unfiltered store: a client it cannot place
must not be able to see another project's collections.

This is the presentation layer: it may import ``config`` and nothing above it.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import unquote, urlparse

from loguru import logger

from indexed.config.collections_registry import CollectionRegistry
from indexed.config.errors import IndexedError
from indexed.config.storage import get_collections_path, get_global_root
from indexed.config.workspace_selection import (
    WorkspaceSelection,
    find_definition,
    load_selection,
)

#: The environment variable the installers write into a host's server entry.
WORKSPACE_ENV = "INDEXED_WORKSPACE"

#: How long a client that advertised `roots` but did not answer gets. Short on
#: purpose: the no-scope answer must arrive "within about a second", and a
#: server that waits forever gives its user nothing to report.
ROOTS_TIMEOUT_SECONDS = 0.75

#: The one sentence a user needs to fix an unscoped server, shared by every
#: no-scope message so the fix cannot drift between them.
NO_SCOPE_FIX = (
    'Fix: add "INDEXED_WORKSPACE": "<absolute path to the repository>" to '
    "this server's env in the host configuration (one line), or start the "
    f"server with `indexed mcp run --workspace <path>` (or set {WORKSPACE_ENV} "
    "in its environment)."
)

#: Set by `indexed mcp run --workspace`, which wins over every other source.
_explicit_workspace: Optional[Path] = None


def set_explicit_workspace(path: Optional[Path]) -> None:
    """Record the `--workspace` value for this process (the CLI calls this once)."""
    global _explicit_workspace
    _explicit_workspace = None if path is None else Path(path).expanduser()


def configured_workspace() -> Optional[tuple[Path, str]]:
    """The scope a source *outside* the protocol named, and what named it.

    ``--workspace`` wins over ``INDEXED_WORKSPACE``; both are authoritative when
    present, so a configured path with no definition is an error naming that
    path rather than a silent fall-through to a different repository.
    """
    if _explicit_workspace is not None:
        return _explicit_workspace, "`--workspace`"
    raw = os.environ.get(WORKSPACE_ENV, "").strip()
    if raw:
        return Path(raw).expanduser(), WORKSPACE_ENV
    return None


class MCPScopeError(IndexedError):
    """A request cannot be given a workspace scope, so it must not be served."""


class NoRequestScopeError(MCPScopeError):
    """The request presents no roots, or no root carries an ``indexed.toml``."""


class AmbiguousRequestScopeError(MCPScopeError):
    """The request's roots resolve to more than one workspace definition."""


class CollectionOutsideScopeError(MCPScopeError):
    """An explicitly named collection is outside the request's scope."""


@dataclass(frozen=True)
class RequestScope:
    """The one workspace definition a request is scoped to."""

    selection: WorkspaceSelection
    #: Always the global store: a definition pins the whole store, so the
    #: server's own storage mode must never decide where a request reads.
    collections_path: Path
    #: The client's roots as resolved filesystem paths (diagnostics only).
    roots: tuple[Path, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return self.selection.names


def root_path(uri: Any) -> Optional[Path]:
    """The filesystem path of a root URI, or ``None`` for a remote root.

    Only ``file://`` roots can hold a worktree definition. Anything else — a
    ``git+ssh://`` root, a URL — is not ignored silently as evidence of scope,
    but it cannot contribute one either.
    """
    parsed = urlparse(str(uri))
    if parsed.scheme != "file":
        return None
    path = Path(unquote(parsed.path))
    return path


def _describe(paths: Iterable[Path]) -> str:
    return ", ".join(f"'{path}'" for path in paths) or "none"


def scope_from_roots(roots: Iterable[Path]) -> RequestScope:
    """Resolve already-parsed root paths to one scope, or raise a named error.

    Roots without a definition contribute nothing: a scratch directory beside a
    repository must not turn a scoped request into an unscoped one. Roots that
    resolve to the *same* definition (a repo root and a subdirectory) are one
    scope, not an ambiguity.
    """
    paths = tuple(roots)
    definitions: dict[Path, Path] = {}
    for root in paths:
        definition = find_definition(root)
        if definition is not None:
            definitions.setdefault(definition, root)

    if not definitions:
        presented = f" ({_describe(paths)})" if paths else " (none presented)"
        raise NoRequestScopeError(
            f"No 'indexed.toml' was found at or above this client's roots"
            f"{presented}. Commit one at the repository root "
            "(see `indexed storage migrate`) or connect the client from a "
            "repository that has one — this server never falls back to every "
            f"collection. {NO_SCOPE_FIX}"
        )
    if len(definitions) > 1:
        raise AmbiguousRequestScopeError(
            "This client's roots resolve to more than one workspace definition "
            f"({_describe(sorted(definitions))}). An indexed MCP request has "
            "exactly one scope; connect one client per repository."
        )

    return _scope_from_definition(next(iter(definitions)), paths)


def scope_from_workspace(workspace: Path, source: str) -> RequestScope:
    """Resolve a scope a *configured* source named (``--workspace`` or env).

    A configured path that holds no definition is an error about that path: it
    is not quietly replaced by the client's roots or by the working directory,
    because a mistyped ``INDEXED_WORKSPACE`` must say so rather than serve a
    different repository.
    """
    workspace = Path(workspace).expanduser()
    definition = find_definition(workspace)
    if definition is None:
        raise NoRequestScopeError(
            f"{source} names '{workspace}', but no 'indexed.toml' was found at "
            f"or above it. {NO_SCOPE_FIX}"
        )
    return _scope_from_definition(definition, (workspace,))


def _scope_from_definition(definition: Path, roots: tuple[Path, ...]) -> RequestScope:
    """Load one discovered definition into a request scope."""
    collections_path = get_collections_path(get_global_root())
    selection = load_selection(
        definition.parent,
        registry=CollectionRegistry(),
        collections_path=collections_path,
        # A search degrades per source (#340): a definition entry the store can
        # no longer serve is reported as a `missing` source, not as a failure
        # that costs the other collections' answer. Broken *files* still raise.
        strict=False,
    )
    # ``find_definition`` just found this file from this directory; if it is gone
    # already (a branch switch between discovery and resolution), fail closed with
    # the scope error rather than serving an unscoped request.
    if selection is None:
        raise NoRequestScopeError(
            f"Workspace definition '{definition}' disappeared while this request "
            "was being resolved. Retry; if the definition is gone, commit one at "
            f"the repository root or connect the client from a repository that has "
            f"one. {NO_SCOPE_FIX}"
        )
    return RequestScope(
        selection=selection, collections_path=collections_path, roots=roots
    )


def _client_advertises_roots(ctx: Any) -> bool:
    """Whether the client said, at initialize, that it can answer ``roots/list``.

    Asking a client that never advertised the capability earns a protocol error
    at best and, against real hosts, a request that is never answered. When the
    session does not expose the check (older FastMCP, a test double), assume
    yes: the timeout still bounds the wait.
    """
    try:
        session = ctx.session
    except Exception:  # noqa: BLE001 - no session yet: ask and let the timeout decide
        return True
    check = getattr(session, "check_client_capability", None)
    if check is None:
        return True
    try:
        from mcp import types

        return bool(check(types.ClientCapabilities(roots=types.RootsCapability())))
    except Exception:  # noqa: BLE001 - an unknown session shape is not "no roots"
        return True


async def request_roots(ctx: Any) -> Optional[tuple[Path, ...]]:
    """The client's roots as paths, or ``None`` when the client did not answer.

    ``None`` is deliberately distinct from ``()``: an answered empty list is the
    client saying "I work nowhere in particular" and is authoritative, while no
    answer (no capability, a protocol error, the timeout) means the protocol
    could not supply a scope and the caller should try its next source.
    """
    if ctx is None or not hasattr(ctx, "list_roots"):
        return None
    if not _client_advertises_roots(ctx):
        logger.debug("MCP client did not advertise the roots capability")
        return None
    try:
        declared = await asyncio.wait_for(
            ctx.list_roots(), timeout=ROOTS_TIMEOUT_SECONDS
        )
    except (asyncio.TimeoutError, TimeoutError):
        # Advertised but silent: the failure this fix exists for. Do not hang
        # the tool call; let the configured/toml sources answer instead.
        logger.debug(
            "MCP client did not answer roots/list within {}s",
            ROOTS_TIMEOUT_SECONDS,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - any failure here means "no answer"
        logger.debug("MCP client did not present roots: {}", exc)
        return None
    return tuple(
        path for path in (root_path(root.uri) for root in declared) if path is not None
    )


async def resolve_request_scope(ctx: Any) -> RequestScope:
    """Resolve *this request's* scope from the documented sources, in order.

    ``--workspace`` → ``INDEXED_WORKSPACE`` → the client's roots → the
    ``indexed.toml`` above the working directory → a named error. Called per
    tool call and per resource read: nothing is cached, so an edited
    ``indexed.toml`` or a switched branch is visible on the next request.

    Raises an :class:`IndexedError` for every way a request can be unplaceable —
    the scope errors below, or ``WorkspaceSelectionError`` out of
    ``load_selection`` when the definition names a collection the store no longer
    serves. The MCP boundary envelopes ``IndexedError``, so an agent always gets
    ``{"error", "type"}`` rather than a protocol error it cannot read.
    """
    configured = configured_workspace()
    if configured is not None:
        workspace, source = configured
        return scope_from_workspace(workspace, source)

    roots = await request_roots(ctx)
    if roots is not None:
        return scope_from_roots(roots)

    # Protocol silent: fall back to the repository the server was started in.
    # This is what makes a hand-written config work without an env line when
    # the host launches the server from the project directory.
    working_directory = Path.cwd()
    definition = find_definition(working_directory)
    if definition is not None:
        logger.debug("MCP scope fell back to {}", definition)
        return _scope_from_definition(definition, (working_directory,))

    raise NoRequestScopeError(
        "No workspace scope could be resolved for this MCP request. Missing: "
        "no '--workspace' flag, no "
        f"'{WORKSPACE_ENV}' in this server's environment, no answer to "
        "'roots/list' (the client does not present roots or did not reply), "
        f"and no 'indexed.toml' at or above '{working_directory}'. "
        f"{NO_SCOPE_FIX}"
    )


def require_in_scope(scope: RequestScope, name: str) -> None:
    """Raise unless ``name`` is selected by the request's definition.

    Membership is judged on the *intended* scope (``selection.scope``), so a name
    the definition lists but the store no longer serves is in scope — it then
    reaches the store and is reported as unusable/missing, which is the true
    problem, instead of being called someone else's collection.
    """
    if name in scope.selection.scope:
        return
    selected = ", ".join(f"'{entry}'" for entry in scope.selection.scope)
    raise CollectionOutsideScopeError(
        f"Collection '{name}' is outside this request's workspace scope: "
        f"'{scope.selection.path}' selects {selected}. Ask the user to add it "
        "to that file, or connect the client from a repository whose "
        "definition selects it."
    )
