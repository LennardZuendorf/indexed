"""Per-request workspace scope for the MCP server (#345).

One long-lived server serves many clients, each in its own repository, so scope
belongs to the request. It is resolved from the first source that can name one,
in this order:

1. ``indexed mcp run --workspace <path>`` — an explicit, process-wide choice;
   the operator's instruction, so it wins over the protocol.
2. MCP **roots** (``roots/list``) — the per-request source, winning whenever
   the client answers. Scope is a function of the request: a client opened in
   another repository must get that repository even when the installer wrote a
   default for a different one. A client that advertises the capability but
   never answers is waited for only ``ROOTS_TIMEOUT_SECONDS`` and then
   treated as silent; a hang is the one failure a user cannot even report.
3. ``INDEXED_WORKSPACE`` in the server's environment — what
   ``indexed install <host>`` writes into the entry it creates: the default
   for a client the protocol could not place (no roots capability, no answer,
   or roots that carry no definition), never a lock on clients that can.
4. The nearest ``indexed.toml`` at or above the server's working directory —
   the same discovery and resolver the CLI and the LSP use. A definition that
   belongs to indexed's own installation — a plugin bundle shipped with an
   ``indexed.toml``, a file inside the installed package, or indexed's own
   source tree — is **not** a workspace: a server started from a plugin cache
   would otherwise scope every roots-less client to indexed's own corpus
   (kanban t_df2ea677).
5. ``NoRequestScopeError`` naming what is missing and the one-line fix.

A tool's optional ``workspace`` selects one of the definitions discovered above.
The server never guesses *which* repository a request belongs to. No source, a
definition that cannot be found where a source points, or two definitions that
disagree is a named error, not an unfiltered store: a client it cannot place
must not be able to see another project's collections.

This is the presentation layer: it may import ``config`` and nothing above it.
"""

from __future__ import annotations

import asyncio
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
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

#: A Claude Code plugin bundle's own manifests. A directory holding one of these
#: is the plugin, not a repository a client opened: the payload ships the
#: project's ``indexed.toml`` beside them, and treating that file as a workspace
#: scopes every roots-less client to indexed's own tree (t_df2ea677).
_PLUGIN_MANIFESTS = (
    Path(".claude-plugin") / "plugin.json",
    Path(".claude-plugin") / "marketplace.json",
)

#: Installed-package directories are an installation, never a workspace.
_INSTALLED_DIR_NAMES = frozenset({"site-packages", "dist-packages"})

#: The distribution name in indexed's own ``pyproject.toml``. A directory whose
#: manifest declares it is indexed's tree, wherever the copy happens to live —
#: a plugin cache, a vendored checkout, a CI archive.
_OWN_DISTRIBUTION = "indexed-sh"


#: Set by the refresh scheduler to learn which collections this server serves.
_scope_listener: Optional[Callable[["RequestScope"], None]] = None


def set_scope_listener(listener: Optional[Callable[["RequestScope"], None]]) -> None:
    global _scope_listener
    _scope_listener = listener


def installation_directories() -> tuple[Path, ...]:
    """The directories this process was *installed* into, if any.

    The running package's own directory, plus the ``site-packages`` it sits in
    when it was installed rather than run from a checkout. A definition found in
    either describes the installation, not the client's project.
    """
    module = Path(__file__).resolve()
    directories = [module.parent.parent]  # .../site-packages/indexed
    directories.extend(
        parent for parent in module.parents if parent.name in _INSTALLED_DIR_NAMES
    )
    return tuple(dict.fromkeys(directories))


def _declares_indexed_itself(root: Path) -> bool:
    """Whether ``root/pyproject.toml`` is indexed's own project manifest."""
    manifest = root / "pyproject.toml"
    try:
        project = tomllib.loads(manifest.read_text(encoding="utf-8")).get("project")
    except OSError, tomllib.TOMLDecodeError:
        return False
    return isinstance(project, dict) and project.get("name") == _OWN_DISTRIBUTION


def is_installation_definition(definition: Path) -> bool:
    """Whether ``definition`` belongs to indexed's own installation.

    Three shapes, one trap — a plausible corpus that is not the user's: a
    plugin bundle (``indexed.toml`` beside ``.claude-plugin/``), a file inside
    the installed package, and indexed's own source tree (its ``pyproject.toml``
    names this distribution). All three are refused rather than resolved.
    """
    root = Path(definition).resolve().parent
    if any((root / manifest).is_file() for manifest in _PLUGIN_MANIFESTS):
        return True
    if _declares_indexed_itself(root):
        return True
    return any(
        root == directory or directory in root.parents
        for directory in installation_directories()
    )


def _is_unexpanded_placeholder(value: str) -> bool:
    """A ``${VAR}`` a host did not substitute is not a path.

    Plugin manifests write ``${CLAUDE_PROJECT_DIR}`` and every host this ships
    for expands it — but a host that does not would otherwise hand the server a
    path made of dollar signs, and the error would name a directory that never
    existed. Treat it as unset so the next source answers.
    """
    return value.startswith("$") or "${" in value


def set_explicit_workspace(path: Optional[Path]) -> None:
    """Record the `--workspace` value for this process (the CLI calls this once)."""
    global _explicit_workspace
    _explicit_workspace = None if path is None else Path(path).expanduser()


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


def _definitions_in(roots: Iterable[Path]) -> set[Path]:
    """The distinct definitions a set of root paths carries.

    Roots without a definition contribute nothing: a scratch directory beside a
    repository must not turn a scoped request into an unscoped one. Roots that
    resolve to the *same* definition (a repo root and a subdirectory) are one
    scope, not an ambiguity.
    """
    definitions: set[Path] = set()
    for root in roots:
        definition = find_definition(root)
        if definition is not None:
            definitions.add(definition)
    return definitions


def _scope_from_definitions(
    definitions: set[Path], roots: tuple[Path, ...], workspace: str | None
) -> RequestScope:
    """Select among discovered definitions without probing a caller-supplied path."""
    if workspace is not None:
        requested = Path(workspace)
        for definition in definitions:
            if requested == definition.parent:
                return _scope_from_definition(definition, roots)
        raise NoRequestScopeError(
            "workspace must be the absolute directory containing one of this "
            f"request's workspace definitions ({_describe(sorted(definitions))})."
        )
    if len(definitions) > 1:
        raise AmbiguousRequestScopeError(
            "This client's roots resolve to more than one workspace definition "
            f"({_describe(sorted(definitions))}). An indexed MCP request has "
            "exactly one scope. Pass workspace to the tool with the absolute "
            "directory containing the desired indexed.toml, or connect one client per repository."
        )
    return _scope_from_definition(next(iter(definitions)), roots)


def scope_from_workspace(
    workspace: Path, source: str, *, requested: str | None = None
) -> RequestScope:
    """Resolve a scope a *configured* source named (``--workspace`` or env).

    A configured path that holds no definition is an error about that path: it
    is not quietly replaced by the working directory, because a mistyped
    ``INDEXED_WORKSPACE`` must say so rather than serve a different
    repository. The env line is only *consulted* after the protocol could not
    name a scope — but once it is, it decides.
    """
    workspace = Path(workspace).expanduser()
    definition = find_definition(workspace)
    if definition is None:
        raise NoRequestScopeError(
            f"{source} names '{workspace}', but no 'indexed.toml' was found at "
            f"or above it. {NO_SCOPE_FIX}"
        )
    return _scope_from_definitions({definition}, (workspace,), requested)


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
    if selection is None or selection.path != definition:
        raise NoRequestScopeError(
            f"Workspace definition '{definition}' disappeared while this request "
            "was being resolved. Retry; if the definition is gone, commit one at "
            f"the repository root or connect the client from a repository that has "
            f"one. {NO_SCOPE_FIX}"
        )
    scope = RequestScope(
        selection=selection, collections_path=collections_path, roots=roots
    )
    if _scope_listener is not None:
        try:
            _scope_listener(scope)
        except Exception as exc:  # noqa: BLE001 - never fail the request
            logger.warning("Scope listener failed: {}", exc)
    return scope


def _environment_workspace() -> str:
    """``INDEXED_WORKSPACE``, ignoring a placeholder the host did not expand."""
    raw = os.environ.get(WORKSPACE_ENV, "").strip()
    if raw and _is_unexpanded_placeholder(raw):
        logger.warning(
            "{} arrived as the literal placeholder '{}' — ignoring it; this "
            "host did not expand the variable",
            WORKSPACE_ENV,
            raw,
        )
        return ""
    return raw


def startup_scope() -> Optional[RequestScope]:
    """The scope the server can name before any request, or ``None``."""
    if _explicit_workspace is not None:
        return scope_from_workspace(_explicit_workspace, "`--workspace`")
    if raw := _environment_workspace():
        return scope_from_workspace(Path(raw), WORKSPACE_ENV)
    definition = find_definition(Path.cwd())
    if definition is None or is_installation_definition(definition):
        return None
    return _scope_from_definition(definition, (Path.cwd(),))


def _client_advertises_roots(session: Any) -> bool:
    """Whether the client said, at initialize, that it can answer ``roots/list``.

    Asking a client that never advertised the capability may hang. If a
    session cannot report capabilities, the request timeout still applies.
    """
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

    No answer (no capability, a protocol error, the timeout) and an answered
    list whose roots carry no definition land the caller in the same place —
    trying its configured sources. Only an answered list with at least one
    definition decides the scope in :func:`resolve_request_scope`.
    """
    try:
        session = ctx.session
    except AttributeError, RuntimeError:
        return None
    if not _client_advertises_roots(session):
        logger.debug("MCP client did not advertise the roots capability")
        return None
    try:
        declared = await asyncio.wait_for(
            session.list_roots(), timeout=ROOTS_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError, TimeoutError:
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
        path
        for path in (root_path(root.uri) for root in declared.roots)
        if path is not None
    )


async def resolve_request_scope(
    ctx: Any, *, workspace: str | None = None
) -> RequestScope:
    """Resolve *this request's* scope from the documented sources, in order.

    ``--workspace`` → the client's roots → ``INDEXED_WORKSPACE`` → the
    ``indexed.toml`` above the working directory → a named error. Roots
    outrank the installer's env because scope is a function of the request:
    one server hosts agents in several repositories, and the env line is a
    process-wide default for a client the protocol cannot place — never a
    lock that pins a roots-capable client to the repository the install
    happened to run in. Called per tool call and per resource read: nothing
    is cached, so an edited ``indexed.toml`` or a switched branch is visible
    on the next request.

    Raises an :class:`IndexedError` for every way a request can be unplaceable —
    the scope errors below, or ``WorkspaceSelectionError`` out of
    ``load_selection`` when the definition names a collection the store no longer
    serves. The MCP boundary envelopes ``IndexedError``, so an agent always gets
    ``{"error", "type"}`` rather than a protocol error it cannot read.
    """
    # Loading a selection may wait for an index swap, so it runs off the event loop.
    # The flag is an instruction, not a default: it wins over the protocol.
    if _explicit_workspace is not None:
        return await asyncio.to_thread(
            scope_from_workspace,
            _explicit_workspace,
            "`--workspace`",
            requested=workspace,
        )

    roots_note = (
        "no answer to 'roots/list' (the client does not present roots or did not reply)"
    )
    roots = await request_roots(ctx)
    if roots is not None:
        definitions = _definitions_in(roots)
        if definitions:
            return await asyncio.to_thread(
                _scope_from_definitions, definitions, roots, workspace
            )
        # The client answered, but no root carries a definition: the protocol
        # could not name a scope either, so the configured sources get a turn.
        presented = _describe(roots) if roots else "an empty list"
        roots_note = (
            f"'roots/list' answered with {presented}, none of which carries "
            "an 'indexed.toml'"
        )

    # The protocol could not name a scope. INDEXED_WORKSPACE — what
    # `indexed install <host>` writes — is the install-time default for
    # exactly this case, and once consulted it is authoritative: a configured
    # path with no definition is an error naming that path, not a silent
    # slide into a different repository.
    if raw := _environment_workspace():
        return await asyncio.to_thread(
            scope_from_workspace,
            Path(raw).expanduser(),
            WORKSPACE_ENV,
            requested=workspace,
        )

    # Nothing named a scope: fall back to the repository the server was
    # started in. This is what makes a hand-written config work without an
    # env line when the host launches the server from the project directory.
    working_directory = Path.cwd()
    definition = find_definition(working_directory)
    if definition is not None and is_installation_definition(definition):
        # The plugin cache is the server's working directory; its bundled
        # indexed.toml describes indexed's own repository. Serving it would
        # answer a user's question from the wrong corpus without failing —
        # worse than refusing, so refuse and name the fix (t_df2ea677).
        raise NoRequestScopeError(
            f"Ignoring '{definition}': it belongs to indexed's own installation "
            f"('{definition.parent}'), not to a project, so it cannot be this "
            "request's workspace. "
            f"{NO_SCOPE_FIX}"
        )
    if definition is not None:
        logger.debug("MCP scope fell back to {}", definition)
        return await asyncio.to_thread(
            _scope_from_definitions, {definition}, (working_directory,), workspace
        )

    raise NoRequestScopeError(
        "No workspace scope could be resolved for this MCP request. Missing: "
        f"no '--workspace' flag, {roots_note}, no "
        f"'{WORKSPACE_ENV}' in this server's environment, "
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


async def watch_definitions(ctx: Any) -> set[Path]:
    """Resolve all roots for this session without broadening a lost scope."""
    if _explicit_workspace is not None:
        scope = await asyncio.to_thread(
            scope_from_workspace, _explicit_workspace, "--workspace"
        )
        return {scope.selection.path}
    if _client_advertises_roots(ctx.session):
        roots = await request_roots(ctx)
        return _definitions_in(roots or ())
    return {(await resolve_request_scope(None)).selection.path}
