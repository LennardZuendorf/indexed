"""Per-request workspace scope for the MCP server (#345).

The server is one process for many clients, so scope is a property of the
request: ``--workspace``, then the client's answered MCP roots, then
``INDEXED_WORKSPACE`` (the installer's default for clients the protocol cannot
place), then the working directory. Nothing that can name a scope is skipped.
What no source can place searches the whole global store; a source that failed
to answer, or names something that cannot be, is still a named error.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Sequence

import pytest
from fastmcp.tools.function_tool import FunctionTool
from mcp.shared.exceptions import MCPError

from indexed.mcp import scope as scope_module
from indexed.mcp.scope import (
    AmbiguousRequestScopeError,
    NoRequestScopeError,
    RequestScope,
    resolve_request_scope,
    set_explicit_workspace,
)
from indexed.config.errors import IndexedError

pytestmark = pytest.mark.unit


# --- harness -----------------------------------------------------------------


class _Root:
    """The one attribute of ``mcp.types.Root`` the resolver reads."""

    def __init__(self, uri: str) -> None:
        self.uri = uri


class _FakeContext:
    """Just enough of a FastMCP ``Context``: an awaitable ``list_roots``."""

    def __init__(self, roots: Sequence[_Root] = (), *, unsupported: bool = False):
        self._roots = list(roots)
        self._unsupported = unsupported

    @property
    def session(self) -> "_FakeContext":
        return self

    def check_client_capability(self, capability: Any) -> bool:
        return not self._unsupported

    async def list_roots(self) -> SimpleNamespace:
        if self._unsupported:
            raise MCPError(code=0, message="List roots not supported")
        return SimpleNamespace(roots=self._roots)


class _SilentContext:
    """Advertises (or at least does not refuse) roots, then never answers."""

    @property
    def session(self) -> "_SilentContext":
        return self

    async def list_roots(self) -> SimpleNamespace:
        await asyncio.sleep(30)
        return SimpleNamespace(roots=[])  # pragma: no cover - the timeout wins


def _root(path: Path) -> _Root:
    return _Root(uri=path.resolve().as_uri())


@pytest.fixture(autouse=True)
def _no_ambient_workspace(monkeypatch: pytest.MonkeyPatch):
    """Every test starts with no configured scope, whatever the shell carries."""
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    set_explicit_workspace(None)
    yield
    set_explicit_workspace(None)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``Path.home()`` at an isolated directory with a global store."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    return home


def _store(home: Path, *names: str) -> Path:
    """Create ``names`` as collections of the global store under ``home``."""
    collections = home / ".indexed" / "data" / "collections"
    for name in names:
        (collections / name).mkdir(parents=True, exist_ok=True)
        (collections / name / "manifest.json").write_text("{}", encoding="utf-8")
    return collections


def _define(root: Path, *names: str) -> Path:
    """Write a committed ``indexed.toml`` at ``root`` selecting ``names``."""
    root.mkdir(parents=True, exist_ok=True)
    entries = ", ".join(f'"{name}"' for name in names)
    path = root / "indexed.toml"
    path.write_text(
        f"version = 1\n\n[collections]\nuse = [{entries}]\n", encoding="utf-8"
    )
    return path


def _resolve(ctx: Any) -> RequestScope:
    return asyncio.run(resolve_request_scope(ctx))


def _assert_global(scope: RequestScope, home: Path, workspace: Path) -> None:
    assert scope.selection is None
    assert scope.names is None
    assert scope.collections_path == home / ".indexed" / "data" / "collections"
    assert scope.workspace == workspace.resolve()


# --- resolution --------------------------------------------------------------


def test_one_root_with_a_definition_scopes_the_request(home: Path, tmp_path: Path):
    collections = _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    definition = _define(alpha, "alpha-docs")

    scope = _resolve(_FakeContext([_root(alpha)]))

    assert scope.selection.names == ("alpha-docs",)
    assert scope.selection.path == definition
    assert scope.collections_path == collections


def test_scope_always_reads_the_global_store(home: Path, tmp_path: Path):
    """A definition pins the global store; the server's own mode never leaks in."""
    collections = _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    # A local store next to the "server workspace" must not be consulted.
    local = tmp_path / "server-cwd" / ".indexed" / "data" / "collections" / "local"
    local.mkdir(parents=True)

    scope = _resolve(_FakeContext([_root(alpha)]))

    assert scope.collections_path == collections


def test_two_clients_two_roots_two_answers(home: Path, tmp_path: Path):
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    beta = tmp_path / "repos" / "beta"
    _define(alpha, "alpha-docs")
    _define(beta, "beta-docs")
    shared = _FakeContext([_root(alpha)])
    other = _FakeContext([_root(beta)])

    assert _resolve(shared).selection.names == ("alpha-docs",)
    assert _resolve(other).selection.names == ("beta-docs",)


def test_no_roots_searches_the_global_store(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """An answered empty roots list continues; with nothing else, the whole store."""
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)

    _assert_global(_resolve(_FakeContext([])), home, nowhere)


def test_a_client_without_the_roots_capability_searches_the_global_store(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)

    _assert_global(_resolve(_FakeContext(unsupported=True)), home, nowhere)


def test_a_root_without_a_definition_searches_the_global_store(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The first root stays the request's workspace for checkout ownership."""
    _store(home, "alpha-docs")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)

    _assert_global(_resolve(_FakeContext([_root(scratch)])), home, scratch)


def test_two_definitions_are_ambiguous(home: Path, tmp_path: Path):
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    beta = tmp_path / "repos" / "beta"
    alpha_definition = _define(alpha, "alpha-docs")
    beta_definition = _define(beta, "beta-docs")

    with pytest.raises(AmbiguousRequestScopeError) as raised:
        _resolve(_FakeContext([_root(alpha), _root(beta)]))

    message = str(raised.value)
    assert str(alpha_definition) in message
    assert str(beta_definition) in message


def test_two_roots_in_one_repository_are_one_scope(home: Path, tmp_path: Path):
    _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    nested = alpha / "src" / "pkg"
    nested.mkdir(parents=True)

    scope = _resolve(_FakeContext([_root(alpha), _root(nested)]))

    assert scope.selection.names == ("alpha-docs",)


def test_a_root_without_a_definition_does_not_widen_a_scoped_request(
    home: Path, tmp_path: Path
):
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    scope = _resolve(_FakeContext([_root(scratch), _root(alpha)]))

    assert scope.selection.names == ("alpha-docs",)


def test_a_non_file_root_is_ignored(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")

    scope = _resolve(
        _FakeContext([_Root(uri="git+ssh://example.invalid/repo"), _root(alpha)])
    )
    assert scope.selection.names == ("alpha-docs",)

    # A non-file root contributes no path, so the answer falls through; with
    # no env and no working-directory definition it is the whole store.
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)
    _assert_global(
        _resolve(_FakeContext([_Root(uri="git+ssh://example.invalid/repo")])),
        home,
        nowhere,
    )


def test_scope_is_re_resolved_per_request(home: Path, tmp_path: Path):
    """A branch switch between two calls must change the answer."""
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    ctx = _FakeContext([_root(alpha)])

    assert _resolve(ctx).selection.names == ("alpha-docs",)

    _define(alpha, "beta-docs")
    assert _resolve(ctx).selection.names == ("beta-docs",)


def test_definition_order_is_preserved(home: Path, tmp_path: Path):
    _store(home, "a-docs", "b-docs")
    repo = tmp_path / "repos" / "alpha"
    _define(repo, "b-docs", "a-docs")

    scope = _resolve(_FakeContext([_root(repo)]))

    assert scope.selection.names == ("b-docs", "a-docs")


# --- configured and fallback sources -----------------------------------------


def test_explicit_workspace_scopes_a_roots_less_request(
    home: Path, tmp_path: Path
) -> None:
    """`indexed mcp run --workspace` works with no client context at all."""
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")

    set_explicit_workspace(alpha)
    scope = _resolve(None)

    assert scope.selection.names == ("alpha-docs",)
    assert scope.selection.path == alpha / "indexed.toml"


def test_indexed_workspace_env_scopes_a_roots_less_request(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What `indexed install <host>` writes into the host's server entry."""
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    monkeypatch.setenv("INDEXED_WORKSPACE", str(alpha))

    scope = _resolve(None)

    assert scope.selection.names == ("alpha-docs",)


def test_the_flag_beats_an_answered_roots_list(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--workspace` is an instruction: it wins over the protocol and the env."""
    _store(home, "alpha-docs", "beta-docs", "gamma-docs")
    alpha = tmp_path / "repos" / "alpha"
    beta = tmp_path / "repos" / "beta"
    gamma = tmp_path / "repos" / "gamma"
    _define(alpha, "alpha-docs")
    _define(beta, "beta-docs")
    _define(gamma, "gamma-docs")
    monkeypatch.setenv("INDEXED_WORKSPACE", str(beta))
    set_explicit_workspace(alpha)

    scope = _resolve(_FakeContext([_root(gamma)]))

    assert scope.selection.names == ("alpha-docs",)


def test_answered_roots_beat_the_installer_env(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The #345 regression: INDEXED_WORKSPACE must not pin a roots-capable client.

    `indexed install <host>` writes the env line into every host entry, so an
    env that outranked roots would make a client opened in another repository
    search the repository the install happened to run in. The env is a default
    for clients the protocol cannot place, never a lock.
    """
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    beta = tmp_path / "repos" / "beta"
    _define(alpha, "alpha-docs")
    _define(beta, "beta-docs")
    monkeypatch.setenv("INDEXED_WORKSPACE", str(beta))

    assert _resolve(_FakeContext([_root(alpha)])).selection.names == ("alpha-docs",)


def test_the_env_answers_when_the_client_is_silent(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Advertised but unanswered roots cost one timeout, then the env decides."""
    _store(home, "beta-docs")
    beta = tmp_path / "repos" / "beta"
    _define(beta, "beta-docs")
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)
    monkeypatch.setenv("INDEXED_WORKSPACE", str(beta))
    monkeypatch.setattr(scope_module, "ROOTS_TIMEOUT_SECONDS", 0.05)

    scope = _resolve(_SilentContext())

    assert scope.selection.names == ("beta-docs",)


def test_the_env_answers_when_the_client_cannot_present_roots(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A roots-less host resolves the repository the installer wrote, instantly."""
    _store(home, "beta-docs")
    beta = tmp_path / "repos" / "beta"
    _define(beta, "beta-docs")
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)
    monkeypatch.setenv("INDEXED_WORKSPACE", str(beta))

    scope = _resolve(_FakeContext(unsupported=True))

    assert scope.selection.names == ("beta-docs",)


def test_the_env_answers_when_roots_carry_no_definition(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Answered roots with no `indexed.toml` continue to the env default."""
    _store(home, "beta-docs")
    beta = tmp_path / "repos" / "beta"
    _define(beta, "beta-docs")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("INDEXED_WORKSPACE", str(beta))

    scope = _resolve(_FakeContext([_root(scratch)]))

    assert scope.selection.names == ("beta-docs",)


def test_the_env_path_without_a_definition_searches_the_global_store(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Authoritative once reached: it never slides into the CWD's definition."""
    _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    plain = tmp_path / "repos" / "plain"
    plain.mkdir(parents=True)
    monkeypatch.setenv("INDEXED_WORKSPACE", str(plain))
    monkeypatch.chdir(alpha)

    _assert_global(_resolve(_FakeContext([])), home, plain)


def test_roots_with_no_definition_fall_back_to_the_working_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CWD is the last resort: only reached when nothing else names a scope."""
    _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.chdir(alpha)

    scope = _resolve(_FakeContext([_root(scratch)]))

    assert scope.selection.names == ("alpha-docs",)


def test_a_client_that_answers_roots_still_decides_the_scope(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Roots are preferred over the working-directory fallback (no regression)."""
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    beta = tmp_path / "repos" / "beta"
    _define(alpha, "alpha-docs")
    _define(beta, "beta-docs")
    # The server happens to run inside beta; the client says alpha.
    monkeypatch.chdir(beta)

    scope = _resolve(_FakeContext([_root(alpha)]))

    assert scope.selection.names == ("alpha-docs",)


def test_a_silent_client_falls_back_to_the_working_directory_definition(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    (alpha / "src").mkdir(exist_ok=True)
    monkeypatch.chdir(alpha / "src")
    monkeypatch.setattr(scope_module, "ROOTS_TIMEOUT_SECONDS", 0.05)

    started = time.monotonic()
    scope = _resolve(_SilentContext())
    elapsed = time.monotonic() - started

    assert scope.selection.names == ("alpha-docs",)
    assert scope.selection.path == alpha / "indexed.toml"
    assert elapsed < 1.0


@pytest.mark.parametrize("source", ["flag", "env"])
@pytest.mark.parametrize("kind", ["missing", "file"])
def test_a_configured_path_that_is_not_a_directory_is_an_error(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    kind: str,
) -> None:
    """A mistyped path must say so, not widen to the whole store."""
    path = tmp_path / "alpah"
    if kind == "file":
        path.write_text("", encoding="utf-8")
    if source == "flag":
        set_explicit_workspace(path)
    else:
        monkeypatch.setenv("INDEXED_WORKSPACE", str(path))

    with pytest.raises(NoRequestScopeError) as raised:
        _resolve(_FakeContext([]))

    message = str(raised.value)
    assert str(path) in message
    assert "directory" in message
    assert ("--workspace" if source == "flag" else "INDEXED_WORKSPACE") in message


def test_an_unanswered_roots_list_never_widens_to_the_global_store(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client has a repository it did not name; the error gives the fix."""
    _store(home, "alpha-docs")
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)
    monkeypatch.setattr(scope_module, "ROOTS_TIMEOUT_SECONDS", 0.05)

    with pytest.raises(NoRequestScopeError) as raised:
        _resolve(_SilentContext())

    message = str(raised.value)
    assert "INDEXED_WORKSPACE" in message
    assert "--workspace" in message
    assert "roots/list" in message


@pytest.mark.parametrize("source", ["env", "bundle"])
def test_a_failed_roots_list_is_an_error_on_every_fallback_path(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """An env directory or an ignored bundle does not answer for the client."""
    plain = tmp_path / "plain"
    plain.mkdir()
    if source == "env":
        monkeypatch.setenv("INDEXED_WORKSPACE", str(plain))
    else:
        _plugin_bundle(plain, "wiki")
    monkeypatch.chdir(plain)

    class _Broken(_FakeContext):
        async def list_roots(self) -> SimpleNamespace:
            raise MCPError(code=0, message="boom")

    with pytest.raises(NoRequestScopeError, match="roots/list"):
        _resolve(_Broken())


@pytest.mark.parametrize(
    "text", ["version = ", "version = 9\n[collections]\nuse = []\n"]
)
def test_a_broken_definition_is_an_error_not_a_fallback(
    home: Path, tmp_path: Path, text: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "indexed.toml").write_text(text, encoding="utf-8")

    with pytest.raises(IndexedError) as raised:
        _resolve(_FakeContext([_root(repo)]))

    assert "indexed.toml" in str(raised.value)


# --- an installation is not a workspace (t_df2ea677) -------------------------


def _plugin_bundle(root: Path, *names: str) -> Path:
    """A directory shaped like a Claude Code plugin payload that ships a toml."""
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "indexed"}', encoding="utf-8"
    )
    return _define(root, *names)


def test_a_plugin_bundles_definition_is_not_a_workspace(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plugin cache is the server's CWD; its toml is indexed's own repo.

    It is ignored: the request is unplaced, never scoped to indexed's corpus.
    """
    _store(home, "wiki", "issues", "code")
    bundle = tmp_path / "plugins" / "cache" / "indexed" / "indexed" / "778ba3fc"
    _plugin_bundle(bundle, "wiki", "issues", "code")
    monkeypatch.chdir(bundle)

    _assert_global(_resolve(_FakeContext(unsupported=True)), home, bundle)


def test_a_plugin_definition_is_ignored_from_a_subdirectory_too(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The walk upward finds the bundle's toml; the refusal follows the file."""
    _store(home, "wiki")
    bundle = tmp_path / "cache" / "indexed" / "abc123"
    _plugin_bundle(bundle, "wiki")
    nested = bundle / "skills" / "index-use"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)

    _assert_global(_resolve(_FakeContext([])), home, nested)


def test_a_definition_inside_the_installed_package_is_not_a_workspace(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A toml shipped inside the installed package describes the installation."""
    _store(home, "wiki")
    site_packages = tmp_path / "venv" / "lib" / "python3.14" / "site-packages"
    package = site_packages / "indexed"
    package.mkdir(parents=True)
    _define(package, "wiki")
    monkeypatch.setattr(scope_module, "installation_directories", lambda: (package,))
    monkeypatch.chdir(package)

    _assert_global(_resolve(_FakeContext(unsupported=True)), home, package)


def test_the_running_package_directory_is_an_installation_directory() -> None:
    """The real predicate, no doubles: our own package dir is the installation."""
    package = Path(scope_module.__file__).resolve().parent.parent

    assert package in scope_module.installation_directories()
    assert scope_module.is_installation_definition(package / "indexed.toml")


def test_indexeds_own_source_tree_is_not_a_workspace(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy of indexed's tree needs no ``.claude-plugin/`` to be recognised."""
    _store(home, "wiki")
    checkout = tmp_path / "vendor" / "indexed"
    checkout.mkdir(parents=True)
    (checkout / "pyproject.toml").write_text(
        '[project]\nname = "indexed-sh"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    _define(checkout, "wiki")
    source = checkout / "src"
    source.mkdir()
    monkeypatch.chdir(source)

    _assert_global(_resolve(_FakeContext(unsupported=True)), home, source)


def test_a_users_own_pyproject_does_not_make_it_an_installation(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The marker is this distribution's name, not the presence of a manifest."""
    _store(home, "alpha-docs")
    project = tmp_path / "repos" / "alpha"
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        '[project]\nname = "alpha-service"\n', encoding="utf-8"
    )
    _define(project, "alpha-docs")
    monkeypatch.chdir(project)

    scope = _resolve(_FakeContext(unsupported=True))

    assert scope.selection.names == ("alpha-docs",)


def test_a_literal_env_placeholder_is_treated_as_unset(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host that did not expand ``${CLAUDE_PROJECT_DIR}`` must not name it."""
    _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    monkeypatch.chdir(alpha)
    monkeypatch.setenv("INDEXED_WORKSPACE", "${CLAUDE_PROJECT_DIR}")

    scope = _resolve(_FakeContext(unsupported=True))

    # The placeholder was skipped and the project's own definition answered —
    # never an error naming a directory called "${CLAUDE_PROJECT_DIR}".
    assert scope.selection.names == ("alpha-docs",)
    assert scope.selection.path == alpha / "indexed.toml"


def test_a_placeholder_env_does_not_rescue_a_plugin_bundle(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unset placeholder + plugin CWD is unplaced, not the bundled toml."""
    _store(home, "wiki")
    bundle = tmp_path / "cache" / "indexed" / "abc123"
    _plugin_bundle(bundle, "wiki")
    monkeypatch.chdir(bundle)
    monkeypatch.setenv("INDEXED_WORKSPACE", "${CLAUDE_PROJECT_DIR}")

    _assert_global(_resolve(_FakeContext(unsupported=True)), home, bundle)


def test_a_users_own_repository_still_scopes_the_working_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The uvx regression: a plain repo with an indexed.toml is still a scope."""
    _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    definition = _define(alpha, "alpha-docs")
    monkeypatch.chdir(alpha)

    scope = _resolve(_FakeContext(unsupported=True))

    assert scope.selection.names == ("alpha-docs",)
    assert scope.selection.path == definition


def test_workspace_selects_one_definition_per_call(home, tmp_path, monkeypatch):
    alpha, beta = tmp_path / "alpha", tmp_path / "beta"
    _store(home, "a", "b")
    _define(alpha, "a")
    _define(beta, "b")
    sub = alpha / "src"
    sub.mkdir()
    ctx = _FakeContext([_root(sub), _root(beta)])
    monkeypatch.setenv("INDEXED_WORKSPACE", str(beta))

    async def both():
        return await asyncio.gather(
            resolve_request_scope(ctx, workspace=str(alpha)),
            resolve_request_scope(ctx, workspace=str(beta)),
        )

    left, right = asyncio.run(both())
    assert left.names == ("a",)
    assert right.names == ("b",)
    with pytest.raises(AmbiguousRequestScopeError, match="workspace"):
        _resolve(ctx)
    ctx._roots = [_root(sub)]
    with pytest.raises(NoRequestScopeError):
        asyncio.run(resolve_request_scope(ctx, workspace=str(beta)))


def test_workspace_preserves_server_authority_and_fallback(home, tmp_path, monkeypatch):
    alpha, beta = tmp_path / "alpha", tmp_path / "beta"
    _store(home, "a", "b")
    _define(alpha, "a")
    _define(beta, "b")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(NoRequestScopeError):
        asyncio.run(resolve_request_scope(None, workspace=str(beta)))
    monkeypatch.chdir(alpha)
    for ctx in (None, _FakeContext(), _FakeContext([_root(beta)])):
        if ctx is not None and ctx._roots:
            set_explicit_workspace(alpha)
        assert asyncio.run(resolve_request_scope(ctx, workspace=str(alpha))).names == (
            "a",
        )
        with pytest.raises(NoRequestScopeError):
            asyncio.run(resolve_request_scope(ctx, workspace=str(beta)))
        monkeypatch.setenv("INDEXED_WORKSPACE", str(alpha))


def test_workspace_rejects_unadvertised_paths(home, tmp_path):
    alpha, beta = tmp_path / "alpha", tmp_path / "beta"
    _store(home, "a", "b")
    _define(alpha, "a")
    _define(beta, "b")
    _define(alpha / "nested", "b")
    (alpha / "escape").symlink_to(beta, target_is_directory=True)
    ctx = _FakeContext([_root(alpha)])
    for path in [
        "",
        ".",
        "file:///alpha",
        "relative",
        str(alpha / "nested"),
        str(beta),
        str(alpha / "escape"),
        str(alpha / "indexed.toml"),
        str(alpha / "missing"),
        str(beta / ".." / "alpha"),
        "bad\x00name",
    ]:
        with pytest.raises(NoRequestScopeError):
            asyncio.run(resolve_request_scope(ctx, workspace=path))


@pytest.mark.parametrize(
    "name,args",
    [
        ("search", ["query"]),
        ("search_collection", ["a", "query"]),
        ("expand", []),
        ("navigate", ["a", "x.py", 0, 0]),
        ("search_history", ["a", "query"]),
        ("open_history", ["a", "handle"]),
    ],
)
def test_workspace_on_every_tool(name, args, home, tmp_path):
    from indexed.mcp.server import mcp
    from indexed.protocols.reference import (
        ResultReference,
        chunk_digest,
        encode_reference,
    )

    _store(home, "a", "b")
    alpha, beta = tmp_path / "alpha", tmp_path / "beta"
    _define(alpha, "a")
    _define(beta, "b")
    ctx = _FakeContext([_root(alpha), _root(beta)])
    tool = asyncio.run(mcp.get_tool(name))
    assert isinstance(tool, FunctionTool)
    assert "workspace" in tool.parameters["properties"]
    assert (
        "absolute" in tool.parameters["properties"]["workspace"]["description"].lower()
    )
    assert "workspace" not in tool.parameters.get("required", [])
    if name == "expand":
        args = [
            encode_reference(
                ResultReference(
                    collection="a", document_id="x", chunk=1, digest=chunk_digest("x")
                )
            )
        ]
    result = asyncio.run(tool.fn(*args, ctx=ctx, workspace=str(tmp_path)))
    assert result["type"] == "NoRequestScopeError"
    if name != "search":
        result = asyncio.run(tool.fn(*args, ctx=ctx, workspace=str(beta)))
        assert result["type"] == "CollectionOutsideScopeError"


@pytest.mark.parametrize("source", ["flag", "roots", "env", "cwd", "watch"])
def test_a_selection_is_loaded_off_the_event_loop(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """It may wait for an index swap, which must not stall other clients."""
    _store(home, "alpha")
    repo = tmp_path / "repo"
    _define(repo, "alpha")
    monkeypatch.chdir(repo if source == "cwd" else tmp_path)
    if source in ("flag", "watch"):
        set_explicit_workspace(repo)
    if source == "env":
        monkeypatch.setenv(scope_module.WORKSPACE_ENV, str(repo))
    ctx: Any = _FakeContext([_root(repo)] if source == "roots" else [])
    threads: list[int] = []
    load = scope_module.load_selection

    def loading(*args: Any, **kwargs: Any) -> Any:
        threads.append(threading.get_ident())
        return load(*args, **kwargs)

    monkeypatch.setattr(scope_module, "load_selection", loading)
    resolve = (
        scope_module.watch_definitions if source == "watch" else resolve_request_scope
    )
    asyncio.run(resolve(ctx))

    assert threads and threading.get_ident() not in threads


@pytest.mark.parametrize("configured", [False, True])
def test_a_root_that_does_not_exist_never_widens(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: bool
):
    """A repository the server cannot see may well have a definition."""
    _store(home, "alpha-docs")
    monkeypatch.chdir(tmp_path)
    if configured:
        monkeypatch.setenv("INDEXED_WORKSPACE", str(tmp_path))
    gone = tmp_path / "gone" / "repo"

    with pytest.raises(NoRequestScopeError, match="gone"):
        _resolve(_FakeContext([_Root(uri=gone.as_uri())]))


@pytest.mark.parametrize("entry", ["directory", "dangling-link"])
def test_an_indexed_toml_that_is_not_a_file_is_an_error(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
):
    _store(home, "alpha-docs")
    repo = tmp_path / "repo"
    repo.mkdir()
    if entry == "directory":
        (repo / "indexed.toml").mkdir()
    else:
        (repo / "indexed.toml").symlink_to(repo / "nowhere")
    monkeypatch.chdir(repo)

    with pytest.raises(IndexedError):
        _resolve(_FakeContext([_root(repo)]))


def test_a_flag_folder_without_a_definition_yields_to_the_roots(
    home: Path, tmp_path: Path
):
    """The flag may narrow or widen nothing a client's own definition scopes."""
    _store(home, "alpha-docs", "beta-docs")
    alpha = tmp_path / "alpha"
    _define(alpha, "alpha-docs")
    empty = tmp_path / "empty"
    empty.mkdir()
    set_explicit_workspace(empty)
    try:
        assert _resolve(_FakeContext([_root(alpha)])).names == ("alpha-docs",)
        _assert_global(_resolve(_FakeContext([_root(empty)])), home, empty)
    finally:
        set_explicit_workspace(None)
