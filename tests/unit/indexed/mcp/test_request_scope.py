"""Per-request workspace scope for the MCP server (#345).

The server is one process for many clients, so scope is a property of the
request: ``--workspace``, then the client's answered MCP roots, then
``INDEXED_WORKSPACE`` (the installer's default for clients the protocol cannot
place), then the working directory. Nothing that can name a scope is skipped,
and what no source can place is a named error — never the whole store.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Sequence

import pytest
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from indexed.mcp import scope as scope_module
from indexed.mcp.scope import (
    AmbiguousRequestScopeError,
    NoRequestScopeError,
    RequestScope,
    resolve_request_scope,
    set_explicit_workspace,
)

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

    async def list_roots(self) -> list[_Root]:
        if self._unsupported:
            raise McpError(ErrorData(code=0, message="List roots not supported"))
        return self._roots


class _SilentContext:
    """Advertises (or at least does not refuse) roots, then never answers."""

    async def list_roots(self) -> list[_Root]:
        await asyncio.sleep(30)
        return []  # pragma: no cover - the timeout wins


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


def test_no_roots_is_a_named_error(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """An answered empty roots list continues; with nothing else, a named error."""
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)

    with pytest.raises(NoRequestScopeError) as raised:
        _resolve(_FakeContext([]))
    assert "root" in str(raised.value).lower()


def test_a_client_without_the_roots_capability_is_a_named_error(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)

    with pytest.raises(NoRequestScopeError) as raised:
        _resolve(_FakeContext(unsupported=True))
    assert "roots" in str(raised.value).lower()
    assert "INDEXED_WORKSPACE" in str(raised.value)


def test_a_root_without_a_definition_is_a_named_error(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Roots that carry no definition fall through; nothing else → named error."""
    _store(home, "alpha-docs")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)

    with pytest.raises(NoRequestScopeError) as raised:
        _resolve(_FakeContext([_root(scratch)]))

    assert "indexed.toml" in str(raised.value)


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
    # no env and no working-directory definition it is the named error.
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)
    with pytest.raises(NoRequestScopeError):
        _resolve(_FakeContext([_Root(uri="git+ssh://example.invalid/repo")]))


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


def test_the_env_path_without_a_definition_is_a_named_error(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Authoritative once reached: a mistyped env must not slide into the CWD."""
    _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    mistyped = tmp_path / "repos" / "alpah"
    mistyped.mkdir(parents=True)
    monkeypatch.setenv("INDEXED_WORKSPACE", str(mistyped))
    # Even a working-directory definition must not rescue a configured path.
    monkeypatch.chdir(alpha)

    with pytest.raises(NoRequestScopeError) as raised:
        _resolve(_FakeContext([]))

    assert str(mistyped) in str(raised.value)
    assert "INDEXED_WORKSPACE" in str(raised.value)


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


def test_a_configured_workspace_without_a_definition_is_a_named_error(
    home: Path, tmp_path: Path
) -> None:
    """A mistyped INDEXED_WORKSPACE must say so, not serve another repository."""
    _store(home, "alpha-docs")
    alpha = tmp_path / "repos" / "alpha"
    _define(alpha, "alpha-docs")
    mistyped = tmp_path / "repos" / "alpah"
    mistyped.mkdir(parents=True)

    set_explicit_workspace(mistyped)

    with pytest.raises(NoRequestScopeError) as raised:
        _resolve(_FakeContext([_root(alpha)]))

    assert str(mistyped) in str(raised.value)
    assert "--workspace" in str(raised.value)


def test_no_source_at_all_is_one_named_error_with_the_fix(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The error names every missing source and the one-line fix."""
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
    assert "indexed.toml" in message
    assert str(nowhere) in message
