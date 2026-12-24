"""Unit tests for the opt-in MCP collection watcher (issue #67 slice 2).

The gate is the contract: with ``[mcp] watch_enabled`` unset the server must
import no watcher module, start no thread and plan nothing. Everything else
here pins the startup-determined scope and the reused data-loss gate.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from indexed.core.facade_config import MCPConfig
from indexed.mcp.watch import WatcherHandle, start_watchers_if_enabled

WATCH_SERVICE_MODULE = "indexed.cli.knowledge.commands.watch_service"


def _forget_watch_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, WATCH_SERVICE_MODULE, raising=False)
    package = sys.modules.get("indexed.cli.knowledge.commands")
    if package is not None:
        monkeypatch.delattr(package, "watch_service", raising=False)


def _manifest(collections_dir: Path, name: str, base_path: Path) -> None:
    from indexed.core.v2.manifest import V2Manifest
    from indexed.protocols.models import ReaderDetails

    coll = collections_dir / name
    coll.mkdir(parents=True)
    time = "2026-01-01T00:00:00Z"
    manifest = V2Manifest.new(
        collection_name=name,
        reader=ReaderDetails(type="localFiles", basePath=str(base_path)),
        embedding_model="sentence-transformers/all-MiniLM-L6-v2",
        dimension=384,
        created_time=time,
        updated_time=time,
        last_modified_document_time=time,
        number_of_documents=0,
        number_of_chunks=0,
    )
    (coll / "manifest.json").write_text(json.dumps(manifest.to_disk()))


def test_gate_off_starts_nothing_and_imports_no_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``watch_enabled=False`` is the default: no module, no thread, no task."""
    _forget_watch_service(monkeypatch)
    threads_before = threading.active_count()

    handle = asyncio.run(
        start_watchers_if_enabled(
            MCPConfig(),
            collections_path=tmp_path,
            config_service=None,
            manifest_factory=None,
        )
    )

    assert handle is None
    assert WATCH_SERVICE_MODULE not in sys.modules
    assert threading.active_count() == threads_before


def test_targets_cover_local_files_only_and_skip_unreadable_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-local sources and missing source paths are skipped, never updated."""
    import indexed.mcp.watch as watch_module

    good_src = tmp_path / "corpus"
    good_src.mkdir()
    (good_src / "a.txt").write_text("hello\n")
    collections = tmp_path / "collections"
    collections.mkdir()
    _manifest(collections, "local-ok", good_src)
    _manifest(collections, "local-vanished", tmp_path / "gone")

    statuses = [
        SimpleNamespace(name="local-ok", source_type="localFiles", indexers=["v2"]),
        SimpleNamespace(name="jira-issues", source_type="jira", indexers=["v2"]),
        SimpleNamespace(
            name="local-vanished", source_type="localFiles", indexers=["v2"]
        ),
        SimpleNamespace(name="no-indexer", source_type="localFiles", indexers=[]),
    ]
    monkeypatch.setattr("indexed.core.engine.status", lambda **_: statuses)

    planned = watch_module._plan_targets(collections, None)

    assert [target.collection for target, _ in planned] == ["local-ok"]
    assert planned[0][1].indexer == "v2"
    assert planned[0][0].scan() is not None


def test_startup_scope_is_fixed_and_stop_joins_the_threads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One task per target, planned once; a later collection is not added."""
    import indexed.mcp.watch as watch_module

    calls: list[str] = []
    target = SimpleNamespace(collection="local-ok", scan=lambda: None)

    def fake_plan(collections_path, config_service):
        calls.append("plan")
        return [(target, SimpleNamespace(name="local-ok"))]

    def fake_watch_one(target, source_config, *, stop_event, **kwargs):
        stop_event.wait(5)

    monkeypatch.setattr(watch_module, "_plan_targets", fake_plan)
    monkeypatch.setattr(watch_module, "_watch_one", fake_watch_one)

    async def scenario() -> None:
        handle = await watch_module.start_watchers_if_enabled(
            MCPConfig(watch_enabled=True),
            collections_path=tmp_path,
            config_service=None,
            manifest_factory=None,
        )
        assert isinstance(handle, WatcherHandle)
        assert len(handle.tasks) == 1
        # A collection created after startup changes nothing: the plan ran once.
        assert calls == ["plan"]
        await handle.stop()
        assert handle.stop_event.is_set()
        assert all(task.done() for task in handle.tasks)

    asyncio.run(scenario())


def test_the_cold_stack_is_warmed_before_any_watcher_thread_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#358: the process's first heavy import has no concurrent importer.

    The import only races if something else can run while it is half done, so
    the fix is ordering, not retrying: ``start_watchers_if_enabled`` warms the
    stack on its own thread before it creates the first watcher task. The old
    shape warmed from inside the first catch-up pass, which put the import on a
    worker thread while FastMCP could be importing the same LlamaIndex modules
    for the first search — and the loser saw a partially initialised
    ``BaseEmbedding`` that stayed in ``sys.modules`` for the whole process.
    """
    import indexed.core.engine as engine_module
    import indexed.mcp.watch as watch_module

    caller_thread = threading.current_thread().name
    warm_calls: list[tuple[str, list[str]]] = []
    passes: list[tuple[str, bool]] = []
    warm_done = threading.Event()

    def fake_warm() -> None:
        # (thread it ran on, the other threads alive while it ran)
        warm_calls.append(
            (
                threading.current_thread().name,
                [t.name for t in threading.enumerate()],
            )
        )
        time.sleep(0.1)  # a watcher thread would have started by now if it could
        warm_done.set()

    def fake_update(configs, **_kwargs):
        passes.append((configs[0].name, warm_done.is_set()))

    def fake_loop(*, apply_update, stop, **_kwargs):
        apply_update()
        stop.wait(5)
        return 0

    targets = [
        (
            SimpleNamespace(collection=f"local-{i}", scan=lambda: None),
            SimpleNamespace(name=f"local-{i}"),
        )
        for i in (1, 2)
    ]
    monkeypatch.setattr(watch_module, "_plan_targets", lambda *_: targets)
    monkeypatch.setattr(watch_module, "warm_shared_stack", fake_warm, raising=False)
    monkeypatch.setattr(engine_module, "update", fake_update)
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands.watch_service.run_watch_loop", fake_loop
    )

    async def scenario() -> None:
        handle = await watch_module.start_watchers_if_enabled(
            MCPConfig(watch_enabled=True),
            collections_path=tmp_path,
            config_service=SimpleNamespace(clear_overlay=lambda: None),
            manifest_factory=None,
        )
        assert isinstance(handle, WatcherHandle)
        assert warm_calls, "the stack must be warm before the call returns"
        await handle.stop()

    asyncio.run(scenario())

    assert len(warm_calls) == 1, (
        f"the cold import must have exactly one owner, not {len(warm_calls)}: "
        f"{warm_calls!r}"
    )
    thread, others = warm_calls[0]
    assert thread != caller_thread, "cold imports must run off the MCP protocol thread"
    watchers = sorted(
        name for name in others if name.startswith("asyncio_") and name != thread
    )
    assert not watchers, f"extra watcher workers raced warm-up: {watchers!r}"
    assert sorted(name for name, _ in passes) == ["local-1", "local-2"], passes
    assert all(saw_warm for _, saw_warm in passes), (
        f"a catch-up pass started before the shared stack was warm: {passes!r}"
    )


def test_a_broken_collection_does_not_stop_the_warm_up_or_the_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#358: one collection's failing pass is its own business.

    The warm-up happens before any pass, so a collection that raises cannot
    hold, reset or bypass it — and the healthy collection still runs.
    """
    import indexed.core.engine as engine_module
    import indexed.mcp.watch as watch_module

    warm_calls: list[int] = []
    passes: list[str] = []
    both_ran = threading.Event()

    def fake_warm() -> None:
        warm_calls.append(1)

    def fake_update(configs, **_kwargs):
        passes.append(configs[0].name)
        if len(passes) == 2:
            both_ran.set()
        if configs[0].name == "broken":
            raise RuntimeError("collection is unreadable")

    def fake_loop(*, apply_update, stop, **_kwargs):
        try:
            apply_update()
        except RuntimeError:
            pass
        stop.wait(5)
        return 0

    targets = [
        (
            SimpleNamespace(collection=name, scan=lambda: None),
            SimpleNamespace(name=name),
        )
        for name in ("broken", "healthy")
    ]
    monkeypatch.setattr(watch_module, "_plan_targets", lambda *_: targets)
    monkeypatch.setattr(watch_module, "warm_shared_stack", fake_warm)
    monkeypatch.setattr(engine_module, "update", fake_update)
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands.watch_service.run_watch_loop", fake_loop
    )

    async def scenario() -> None:
        handle = await watch_module.start_watchers_if_enabled(
            MCPConfig(watch_enabled=True),
            collections_path=tmp_path,
            config_service=SimpleNamespace(clear_overlay=lambda: None),
            manifest_factory=None,
        )
        assert isinstance(handle, WatcherHandle)
        await asyncio.to_thread(both_ran.wait, 5.0)
        await handle.stop()

    asyncio.run(scenario())

    assert len(warm_calls) == 1, warm_calls
    assert sorted(passes) == ["broken", "healthy"], passes


def test_a_broken_warm_up_does_not_stop_the_watchers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#358: an unusable install must not turn the watcher into a crash.

    The warm-up is an optimisation: when it fails, each pass imports the stack
    itself and is where the real error surfaces. Failure must not abort startup.
    """
    import indexed.core.engine as engine_module
    import indexed.mcp.watch as watch_module

    warm_calls: list[int] = []
    passes: list[str] = []

    def fake_warm() -> None:
        warm_calls.append(1)
        raise ImportError("llama_index is not installed")

    def fake_update(configs, **_kwargs):
        passes.append(configs[0].name)

    def fake_loop(*, apply_update, stop, **_kwargs):
        apply_update()
        stop.wait(5)
        return 0

    targets = [
        (
            SimpleNamespace(collection=f"local-{i}", scan=lambda: None),
            SimpleNamespace(name=f"local-{i}"),
        )
        for i in (1, 2)
    ]
    monkeypatch.setattr(watch_module, "_plan_targets", lambda *_: targets)
    monkeypatch.setattr(watch_module, "warm_shared_stack", fake_warm)
    monkeypatch.setattr(engine_module, "update", fake_update)
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands.watch_service.run_watch_loop", fake_loop
    )

    async def scenario() -> None:
        handle = await watch_module.start_watchers_if_enabled(
            MCPConfig(watch_enabled=True),
            collections_path=tmp_path,
            config_service=SimpleNamespace(clear_overlay=lambda: None),
            manifest_factory=None,
        )
        assert isinstance(handle, WatcherHandle), (
            "a failed warm-up must not swallow the watchers"
        )
        await handle.stop()

    asyncio.run(scenario())

    assert len(warm_calls) == 1, warm_calls
    assert sorted(passes) == ["local-1", "local-2"], passes


def test_missing_source_directory_is_never_a_signature(tmp_path: Path) -> None:
    """The reused data-loss gate: no directory ⇒ ``None`` ⇒ no update."""
    from indexed.cli.knowledge.commands import watch_service

    src = tmp_path / "corpus"
    src.mkdir()
    collections = tmp_path / "collections"
    collections.mkdir()
    _manifest(collections, "local-ok", src)

    target = watch_service.resolve_watch_target("local-ok", collections)
    assert target is not None and target.scan() is not None

    src.rmdir()
    assert target.scan() is None


def test_lifespan_with_gate_off_never_imports_the_watcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lifespan's off-path adds no import and no watcher start."""
    import indexed.mcp.server as server_module

    prewarmed: list[str] = []
    monkeypatch.setattr(
        "indexed.parsing._model_window.prewarm_tokenizer",
        lambda: prewarmed.append("prewarm") or True,
        raising=False,
    )
    _forget_watch_service(monkeypatch)
    cli_context = MagicMock(collections_path=Path("/nonexistent/collections"))
    monkeypatch.setattr(server_module, "get_config", lambda: MagicMock())
    monkeypatch.setattr(server_module, "register_app_config", lambda _cs: None)
    monkeypatch.setattr(server_module, "resolve_cli_context", lambda _ctx: cli_context)
    monkeypatch.setattr(
        server_module,
        "_get_config",
        lambda model_cls: MCPConfig() if model_cls is MCPConfig else MagicMock(),
    )
    monkeypatch.setattr(server_module, "resolve_engine_selector", lambda *_: "1")

    async def scenario() -> None:
        async with server_module.lifespan(MagicMock()) as state:
            assert state["mcp_config"].watch_enabled is False

    asyncio.run(scenario())
    assert WATCH_SERVICE_MODULE not in sys.modules
    # No watcher ⇒ no worker thread to race ⇒ no eager tokenizer load.
    assert prewarmed == []


def test_lifespan_warms_the_tokenizer_before_starting_watchers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#335: the first ``transformers`` import happens before any watcher thread."""
    import indexed.mcp.server as server_module
    import indexed.mcp.watch as watch_module
    import indexed.parsing._model_window as model_window

    events: list[str] = []
    stop = AsyncMock()

    def fake_prewarm() -> bool:
        events.append("prewarm")
        return True

    async def fake_start(*_args: object, **_kwargs: object) -> SimpleNamespace:
        events.append("start")
        return SimpleNamespace(stop=stop)

    monkeypatch.setattr(model_window, "prewarm_tokenizer", fake_prewarm)
    monkeypatch.setattr(watch_module, "start_watchers_if_enabled", fake_start)
    cli_context = MagicMock(collections_path=Path("/tmp/collections"))
    monkeypatch.setattr(server_module, "get_config", lambda: MagicMock())
    monkeypatch.setattr(server_module, "register_app_config", lambda _cs: None)
    monkeypatch.setattr(server_module, "resolve_cli_context", lambda _ctx: cli_context)
    monkeypatch.setattr(
        server_module,
        "_get_config",
        lambda model_cls: (
            MCPConfig(watch_enabled=True) if model_cls is MCPConfig else MagicMock()
        ),
    )
    monkeypatch.setattr(server_module, "resolve_engine_selector", lambda *_: "1")

    async def scenario() -> None:
        async with server_module.lifespan(MagicMock()):
            # A search is served only after the lifespan yields; the ordering
            # assertion is that the warm-up already ran by then.
            events.append("serving")

    asyncio.run(scenario())

    assert events == ["prewarm", "start", "serving"]
    stop.assert_awaited_once()


def test_lifespan_starts_and_stops_watchers_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The enabled path starts the supervisor and always stops it on exit."""
    import indexed.mcp.server as server_module
    import indexed.mcp.watch as watch_module

    # The real warm-up would load `transformers`; only the wiring is under test.
    monkeypatch.setattr(
        "indexed.parsing._model_window.prewarm_tokenizer",
        lambda: True,
        raising=False,
    )
    cli_context = MagicMock(collections_path=Path("/tmp/collections"))
    stop = AsyncMock()
    handle = SimpleNamespace(stop=stop)
    start = AsyncMock(return_value=handle)
    monkeypatch.setattr(watch_module, "start_watchers_if_enabled", start)
    monkeypatch.setattr(server_module, "get_config", lambda: MagicMock())
    monkeypatch.setattr(server_module, "register_app_config", lambda _cs: None)
    monkeypatch.setattr(server_module, "resolve_cli_context", lambda _ctx: cli_context)
    monkeypatch.setattr(
        server_module,
        "_get_config",
        lambda model_cls: (
            MCPConfig(watch_enabled=True) if model_cls is MCPConfig else MagicMock()
        ),
    )
    monkeypatch.setattr(server_module, "resolve_engine_selector", lambda *_: "1")

    async def scenario() -> None:
        async with server_module.lifespan(MagicMock()) as state:
            assert state["mcp_config"].watch_enabled is True
        stop.assert_awaited_once()

    asyncio.run(scenario())
    start.assert_awaited_once()
    assert start.await_args is not None
    kwargs = start.await_args.kwargs
    assert kwargs["collections_path"] == cli_context.collections_path
    assert callable(kwargs["manifest_factory"])


def test_managed_config_and_duplicate_sessions(tmp_path):
    from indexed.cli.watch_config import WatchConfig
    from indexed.mcp.watch import ManagedSubscriptions

    assert (
        MCPConfig().managed_debounce_seconds
        == WatchConfig().managed_debounce_seconds
        == 5
    )
    assert MCPConfig(watch_debounce_seconds=2).managed_debounce_seconds == 2
    assert WatchConfig(debounce_seconds=3).managed_debounce_seconds == 3

    async def scenario():
        sessions = ManagedSubscriptions(MCPConfig(watch_enabled=True), None)
        first, second = object(), object()
        root = tmp_path / "indexed.toml"
        sessions.subscribe(first, {root})
        sessions.subscribe(second, {root})
        assert len(sessions.workers) == 1
        stopped = sessions.workers[root]
        sessions.subscribe(first, set())
        assert not stopped.is_set()
        sessions.subscribe(second, set())
        assert stopped.is_set()
        assert not sessions.workers
        await sessions.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("with_roots", [True, False])
def test_managed_cli_and_mcp_init_refresh_is_scoped(tmp_path, monkeypatch, with_roots):
    import os
    from typer.testing import CliRunner
    from fastmcp import Client
    from llama_index.core.embeddings import MockEmbedding
    from indexed.cli.app import app
    from indexed.config import reload
    from indexed.config.checkout_generations import resolve_checkout
    from indexed.mcp.server import mcp
    from scripts.developer_eval_workflows import _seed, _source

    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    _seed(repo, dict(os.environ))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("INDEXED__MCP__WATCH_ENABLED", "true")
    monkeypatch.setenv("INDEXED__MCP__WATCH_POLL_INTERVAL_SECONDS", "0.05")
    monkeypatch.setenv("INDEXED__MCP__WATCH_DEBOUNCE_SECONDS", "0.15")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    monkeypatch.setattr(
        "indexed.core.v2.embedding.local.build_embed_model",
        lambda *a, **k: MockEmbedding(embed_dim=8),
    )
    monkeypatch.setattr("indexed.parsing._model_window.prewarm_tokenizer", lambda: True)
    monkeypatch.setattr("indexed.mcp.watch.warm_shared_stack", lambda: None)
    monkeypatch.chdir(repo)
    (repo / "indexed.toml").write_text(
        'version = 1\n[collections]\nuse = ["checkout"]\n'
    )
    reload()

    def cli(*args):
        result = CliRunner().invoke(app, ["--simple-output", "index", *args])
        assert result.exit_code == 0, (result.stdout, result.stderr, result.exception)

    cli(
        "create",
        "files",
        "--path",
        str(repo),
        "--collection",
        "checkout",
        "--checkout-index",
        "--include",
        "api[.]py",
        "--no-cache",
    )
    coll = home / ".indexed/data/collections/checkout"
    (repo / "api.py").write_text(_source("cli"))
    cli("watch", "checkout", "--once")
    state = resolve_checkout(repo, coll)
    assert state and state.freshness == "active"
    (repo / "api.py").write_text(_source("mcp"))
    if with_roots:
        monkeypatch.chdir(home)

    async def scenario():
        # Roots and disconnect callbacks require a connection-scoped handshake.
        roots = [repo.as_uri()] if with_roots else None
        async with Client(mcp, roots=roots, mode="legacy") as client:
            assert client.is_connected()
            async with asyncio.timeout(12):
                while True:
                    state = await asyncio.to_thread(resolve_checkout, repo, coll)
                    if state and state.freshness == "active":
                        return
                    await asyncio.sleep(0.1)

    asyncio.run(scenario())


def test_bad_managed_collection_isolated_at_startup_and_poll(tmp_path, monkeypatch):
    from indexed.mcp.watch import ManagedSubscriptions, _plan_targets

    source = tmp_path / "source"
    source.mkdir()
    for name in ("broken", "ordinary", "healthy"):
        _manifest(tmp_path, name, source)
    (tmp_path / "broken/.checkout-index").symlink_to(source)
    (tmp_path / "healthy/.checkout-index").mkdir()
    statuses = [
        SimpleNamespace(name=name, source_type="localFiles", indexers=["v2"])
        for name in ("broken", "ordinary", "healthy")
    ]
    monkeypatch.setattr("indexed.core.engine.status", lambda **_: statuses)
    assert [target.collection for target, _ in _plan_targets(tmp_path, None)] == [
        "ordinary"
    ]
    scope = SimpleNamespace(
        collections_path=tmp_path,
        selection=SimpleNamespace(names=["broken", "healthy"]),
    )
    monkeypatch.setattr("indexed.mcp.scope._scope_from_definition", lambda *_: scope)
    worker = MagicMock()
    monkeypatch.setattr(
        "indexed.cli.knowledge.commands.watch_service.checkout_watch", lambda *_: worker
    )
    sessions = ManagedSubscriptions(MCPConfig(watch_enabled=True), None)
    watches = {}
    for _ in range(2):
        sessions._step(tmp_path / "indexed.toml", threading.Event(), watches)
    assert worker.step.call_count == 2
