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
5. The whole global store, when no source names a definition. That includes a
   ``--workspace`` or ``INDEXED_WORKSPACE`` directory without one.

A tool's optional ``workspace`` selects one of the definitions discovered above.
The server never guesses *which* repository a request belongs to, and a failure
is not an absence. A broken definition, two roots that disagree, a configured
path that is not a directory, a ``workspace`` that matches no definition, or a
client that advertises roots but does not answer (when it would otherwise reach
the whole store) is a named error.

This is the presentation layer: it may import ``config`` and nothing above it.
"""

from __future__ import annotations

import asyncio
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlparse
from urllib.request import url2pathname

from loguru import logger

from indexed.config.collection_names import is_valid_collection_name
from indexed.config.collections_registry import CollectionRegistry
from indexed.config.errors import IndexedError
from indexed.config.storage import get_collections_path, get_global_root
from indexed.config.workspace_selection import (
    WorkspaceSelection,
    find_definition,
    find_git_root,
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
    """The request cannot be placed, and must not fall back to the whole store."""


class AmbiguousRequestScopeError(MCPScopeError):
    """The request's roots resolve to more than one workspace definition."""


class CollectionOutsideScopeError(MCPScopeError):
    """An explicitly named collection is outside the request's scope."""


@dataclass(frozen=True)
class RequestScope:
    """What a request reads: one definition's selection, or the whole store."""

    #: ``None`` when no definition applies: the whole store.
    selection: Optional[WorkspaceSelection]
    #: Always the global store: a definition pins the whole store, so the
    #: server's own storage mode must never decide where a request reads.
    collections_path: Path
    #: The client's roots as resolved filesystem paths.
    roots: tuple[Path, ...]
    #: The directory that owns the request's checkouts.
    workspace: Path

    @property
    def names(self) -> Optional[tuple[str, ...]]:
        return None if self.selection is None else self.selection.names

    @property
    def intended_names(self) -> Optional[list[str]]:
        """For ``status``: ``None`` reads the whole store, ``[]`` reads nothing."""
        return None if self.selection is None else list(self.selection.scope)


def root_path(uri: Any) -> Optional[Path]:
    """The filesystem path of a root URI, or ``None`` for a remote root.

    Only ``file://`` roots can hold a worktree definition. Anything else — a
    ``git+ssh://`` root, a URL — is not ignored silently as evidence of scope,
    but it cannot contribute one either.
    """
    parsed = urlparse(str(uri))
    if parsed.scheme != "file":
        return None
    # url2pathname also turns Windows' ``/C:/repo`` into a drive path.
    return Path(url2pathname(parsed.path))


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
        raise _unmatched_workspace(definitions)
    if len(definitions) > 1:
        raise AmbiguousRequestScopeError(
            "This client's roots resolve to more than one workspace definition "
            f"({_describe(sorted(definitions))}). An indexed MCP request has "
            "exactly one scope. Pass workspace to the tool with the absolute "
            "directory containing the desired indexed.toml, or connect one client per repository."
        )
    return _scope_from_definition(next(iter(definitions)), roots)


def _unmatched_workspace(definitions: set[Path]) -> NoRequestScopeError:
    return NoRequestScopeError(
        "workspace must be the absolute directory containing one of this "
        f"request's workspace definitions ({_describe(sorted(definitions))})."
    )


def _global_scope(
    directory: Path,
    *,
    roots: tuple[Path, ...] = (),
    requested: str | None = None,
    unanswered: bool = False,
) -> RequestScope:
    """The fallback for a request no definition places. Never listened to."""
    if requested is not None:
        raise _unmatched_workspace(set())
    if gone := [root for root in roots if not root.exists()]:
        raise NoRequestScopeError(
            f"This client's roots name {_describe(gone)}, which does not exist "
            "here, so its repository is unknown and the global store is not "
            f"searched. {NO_SCOPE_FIX}"
        )
    if unanswered:
        raise NoRequestScopeError(
            "This client advertises roots but did not answer 'roots/list', and "
            "no other source names an 'indexed.toml', so its repository is "
            f"unknown and the global store is not searched. {NO_SCOPE_FIX}"
        )
    for place in roots or (directory,):
        entry = find_definition(place, any_entry=True)
        if entry is not None and not entry.is_file():
            raise NoRequestScopeError(
                f"'{entry}' is not a readable file, so this repository's scope "
                "is unknown and the global store is not searched."
            )
    return RequestScope(
        selection=None,
        collections_path=get_collections_path(get_global_root()),
        roots=roots,
        # A repository root owns checkouts; a scratch folder listed first does not.
        workspace=next(
            (root for root in roots if find_git_root(root)),
            roots[0] if roots else directory,
        ).resolve(),
    )


def scope_from_workspace(
    workspace: Path,
    source: str,
    *,
    requested: str | None = None,
    roots: tuple[Path, ...] = (),
    unanswered: bool = False,
) -> RequestScope:
    """Resolve a scope a *configured* source named (``--workspace`` or env).

    A directory without a definition means the whole store; it is never quietly
    replaced by the working directory's repository. A path that is not a
    directory is an error: a mistyped ``INDEXED_WORKSPACE`` must not widen.
    """
    workspace = Path(workspace).expanduser()
    definition = find_definition(workspace)
    if definition is not None:
        return _scope_from_definitions({definition}, (workspace,), requested)
    if not workspace.is_dir():
        raise NoRequestScopeError(
            f"{source} names '{workspace}', which is not a directory. {NO_SCOPE_FIX}"
        )
    return _global_scope(
        workspace, roots=roots, requested=requested, unanswered=unanswered
    )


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
        selection=selection,
        collections_path=collections_path,
        roots=roots,
        workspace=selection.path.parent,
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
    """The defined scope the server can name before any request, or ``None``."""
    if _explicit_workspace is not None:
        scope = scope_from_workspace(_explicit_workspace, "`--workspace`")
        return scope if scope.selection is not None else None
    if raw := _environment_workspace():
        scope = scope_from_workspace(Path(raw), WORKSPACE_ENV)
        return scope if scope.selection is not None else None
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


#: The key a modern client answers the roots question under.
ROOTS_KEY = "roots"


def _is_modern(ctx: Any) -> bool:
    """Whether this request's protocol has no back-channel to ask over."""
    from mcp_types.version import MODERN_PROTOCOL_VERSIONS

    request = getattr(ctx, "request_context", None)
    return getattr(request, "protocol_version", None) in MODERN_PROTOCOL_VERSIONS


def roots_question(ctx: Any) -> Any:
    """What to answer instead of the result so the client sends its roots, or ``None``.

    A modern client is asked inside the reply and retries with the answer
    (SEP-2322); ``roots/list`` cannot be sent to it.
    """
    if not _is_modern(ctx) or ctx.input_responses is not None:
        return None
    if not _client_advertises_roots(ctx.session):
        return None
    flag = _explicit_workspace
    if flag is not None and (find_definition(flag) is not None or not flag.is_dir()):
        return None
    from mcp import types

    return types.InputRequiredResult(
        input_requests={ROOTS_KEY: types.ListRootsRequest()}
    )


def _answered_roots(ctx: Any) -> Optional[tuple[Path, ...]]:
    declared = getattr((ctx.input_responses or {}).get(ROOTS_KEY), "roots", None)
    if declared is None:
        return None
    return _root_paths(declared)


def _root_paths(declared: Iterable[Any]) -> tuple[Path, ...]:
    return tuple(
        path for path in (root_path(root.uri) for root in declared) if path is not None
    )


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
    if _is_modern(ctx):
        return _answered_roots(ctx)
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
    return _root_paths(declared.roots)


def _owes_roots(ctx: Any) -> bool:
    """Whether a missing answer is a failure, not a client without roots."""
    try:
        session = ctx.session
    except AttributeError, RuntimeError:
        return False
    return _client_advertises_roots(session)


async def resolve_request_scope(
    ctx: Any, *, workspace: str | None = None
) -> RequestScope:
    """Resolve *this request's* scope from the documented sources, in order.

    ``--workspace`` → the client's roots → ``INDEXED_WORKSPACE`` → the
    ``indexed.toml`` above the working directory → the whole global store. Roots
    outrank the installer's env because scope is a function of the request:
    one server hosts agents in several repositories, and the env line is a
    process-wide default for a client the protocol cannot place — never a
    lock that pins a roots-capable client to the repository the install
    happened to run in. Called per tool call and per resource read: nothing
    is cached, so an edited ``indexed.toml`` or a switched branch is visible
    on the next request.

    Raises an :class:`IndexedError` for every way a request can be unplaceable —
    the scope errors above, or ``WorkspaceSelectionError`` out of
    ``load_selection`` for a broken definition. The MCP boundary envelopes
    ``IndexedError``, so an agent always gets ``{"error", "type"}`` rather than a
    protocol error it cannot read.
    """
    # Loading a selection may wait for an index swap, so it runs off the event loop.
    # The flag is an instruction, not a default: it wins over the protocol.
    # A folder without a definition only widens, so a client's own file outranks it.
    flag = _explicit_workspace
    if flag is not None and (find_definition(flag) is not None or not flag.is_dir()):
        return await asyncio.to_thread(
            scope_from_workspace, flag, "`--workspace`", requested=workspace
        )

    roots = await request_roots(ctx)
    unanswered = roots is None and _owes_roots(ctx)
    if roots:
        definitions = _definitions_in(roots)
        if definitions:
            return await asyncio.to_thread(
                _scope_from_definitions, definitions, roots, workspace
            )

    if flag is not None:
        return await asyncio.to_thread(
            scope_from_workspace,
            flag,
            "`--workspace`",
            requested=workspace,
            roots=roots or (),
            unanswered=unanswered,
        )

    # The protocol could not name a scope. INDEXED_WORKSPACE — what
    # `indexed install <host>` writes — is the install-time default for
    # exactly this case, and once consulted it is authoritative.
    if raw := _environment_workspace():
        return await asyncio.to_thread(
            scope_from_workspace,
            Path(raw).expanduser(),
            WORKSPACE_ENV,
            requested=workspace,
            roots=roots or (),
            unanswered=unanswered,
        )

    # Nothing named a scope: the repository the server was started in. This is
    # what makes a hand-written config work without an env line when the host
    # launches the server from the project directory.
    working_directory = Path.cwd()
    definition = find_definition(working_directory)
    if definition is not None and is_installation_definition(definition):
        # A plugin cache's bundled indexed.toml describes indexed's own
        # repository, not the user's (t_df2ea677).
        logger.debug("Ignoring indexed's own '{}'", definition)
        definition = None
    if definition is not None:
        logger.debug("MCP scope fell back to {}", definition)
        return await asyncio.to_thread(
            _scope_from_definitions, {definition}, (working_directory,), workspace
        )

    return _global_scope(
        working_directory,
        roots=roots or (),
        requested=workspace,
        unanswered=unanswered,
    )


def require_in_scope(scope: RequestScope, name: str) -> None:
    """Raise unless ``name`` is selected by the request's definition.

    Without a definition every collection of the store is in scope, but a path
    is not a collection.

    Membership is judged on the *intended* scope (``selection.scope``), so a name
    the definition lists but the store no longer serves is in scope — it then
    reaches the store and is reported as unusable/missing, which is the true
    problem, instead of being called someone else's collection.
    """
    if scope.selection is None:
        if is_valid_collection_name(name):
            return
        raise CollectionOutsideScopeError(f"'{name}' is not a collection name.")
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
    flag = _explicit_workspace
    if flag is not None and find_definition(flag) is not None:
        scope = await asyncio.to_thread(scope_from_workspace, flag, "--workspace")
    elif _client_advertises_roots(ctx.session):
        roots = await request_roots(ctx)
        return _definitions_in(roots or ())
    else:
        scope = await resolve_request_scope(None)
    # A whole-store scope has no definition to watch.
    return set() if scope.selection is None else {scope.selection.path}
