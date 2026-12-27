"""Which collections the server watches, and when it starts a worker."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from loguru import logger

from indexed.core import refresh_state
from indexed.mcp import refresh, scope
from indexed.mcp.server import lifespan, mcp

HOUR = 3600.0
STORE = Path("/store")


def _collection(
    base: Path, name: str, *, hours_old: float = 2, source: str = "jira"
) -> None:
    (base / name).mkdir(parents=True, exist_ok=True)
    updated = datetime.now(timezone.utc) - timedelta(hours=hours_old)
    (base / name / "manifest.json").write_text(
        json.dumps(
            {
                "version": "2",
                "createdTime": "c1",
                "updatedTime": updated.isoformat(),
                "reader": {"type": source},
            }
        )
    )


class _Process:
    def __init__(self, argv: list[str], **kwargs: Any) -> None:
        self.argv, self.kwargs = argv, kwargs
        self.returncode: int | None = None
        self.terminated = False

    @property
    def name(self) -> str:
        return next(a for a in self.argv if a.startswith("--name=")).split("=")[1]

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout: float | None = None) -> int:
        assert self.returncode is not None
        return self.returncode


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[_Process]:
    processes: list[_Process] = []

    def popen(argv: list[str], **kwargs: Any) -> _Process:
        processes.append(_Process(argv, **kwargs))
        return processes[-1]

    monkeypatch.setattr(refresh.subprocess, "Popen", popen)
    return processes


def _scheduler(base: Path, *names: str, definition: str = "/repo") -> Any:
    scheduler = refresh.RefreshScheduler(HOUR)
    scheduler.register(Path(definition), base, dict.fromkeys(names, HOUR))
    return scheduler


def test_the_shortest_interval_wins_and_a_reread_replaces() -> None:
    scheduler = refresh.RefreshScheduler(HOUR)
    scheduler.register(Path("/a"), STORE, {"wiki": 7200.0})
    scheduler.register(Path("/b"), STORE, {"wiki": 600.0})
    assert scheduler.interval_of(STORE, "wiki") == 600

    scheduler.register(Path("/b"), STORE, {"wiki": None})  # "off" in that file
    assert scheduler.interval_of(STORE, "wiki") == 7200

    scheduler.register(Path("/a"), STORE, {})
    assert scheduler.interval_of(STORE, "wiki") is None


def test_one_worker_at_a_time_in_turns(tmp_path: Path, spawned: list[_Process]) -> None:
    _collection(tmp_path, "a")
    _collection(tmp_path, "b")
    scheduler = _scheduler(tmp_path, "a", "b")

    scheduler.tick()
    scheduler.tick()
    assert [p.name for p in spawned] == ["a"]

    spawned[0].returncode = 0
    scheduler.tick()
    spawned[1].returncode = 0
    assert [p.name for p in spawned] == ["a", "b"]


def test_the_worker_is_cut_off_from_the_protocol_streams(
    tmp_path: Path, spawned: list[_Process]
) -> None:
    _collection(tmp_path, "a")

    _scheduler(tmp_path, "a").tick()

    (process,) = spawned
    assert process.argv[:4] == [
        sys.executable,
        "-I",
        "-m",
        "indexed.mcp.refresh_worker",
    ]
    assert f"--collections-path={tmp_path}" in process.argv
    assert "--interval=3600.0" in process.argv
    assert process.kwargs["stdin"] is subprocess.DEVNULL
    assert process.kwargs["stdout"] not in (None, sys.stdout)
    assert process.kwargs["stderr"] not in (None, sys.stderr)
    assert process.kwargs["start_new_session"]


def test_only_due_remote_collections_are_started(
    tmp_path: Path, spawned: list[_Process]
) -> None:
    _collection(tmp_path, "fresh", hours_old=0)
    _collection(tmp_path, "local", source="localFiles")
    _collection(tmp_path, "backed-off")
    refresh_state.write_state(
        tmp_path,
        "backed-off",
        refresh_state.record_attempt(None, "c1", HOUR, datetime.now(timezone.utc)),
    )
    scheduler = _scheduler(tmp_path, "fresh", "local", "backed-off", "gone")

    scheduler.tick()

    assert spawned == []


@pytest.mark.parametrize("code", [3, 1])
def test_a_worker_that_recorded_nothing_is_not_respawned_at_once(
    tmp_path: Path, spawned: list[_Process], code: int
) -> None:
    _collection(tmp_path, "a")
    scheduler = _scheduler(tmp_path, "a")
    scheduler.tick()
    spawned[0].returncode = code

    scheduler.tick()
    scheduler.tick()

    assert len(spawned) == 1


def test_a_recorded_failure_leaves_the_pace_to_the_sidecar(
    tmp_path: Path, spawned: list[_Process]
) -> None:
    _collection(tmp_path, "a")
    scheduler = _scheduler(tmp_path, "a")

    def record(when: datetime) -> None:
        state = refresh_state.record_attempt(None, "c1", HOUR, when)
        refresh_state.write_state(tmp_path, "a", state)

    scheduler.tick()
    record(datetime.now(timezone.utc))  # what the worker does before it fails
    spawned[0].returncode = 1
    scheduler.tick()
    assert len(spawned) == 1

    record(datetime.now(timezone.utc) - timedelta(days=1))  # the back-off passed
    scheduler.tick()
    assert len(spawned) == 2


def test_nothing_is_started_after_stop(tmp_path: Path, spawned: list[_Process]) -> None:
    _collection(tmp_path, "a")
    scheduler = _scheduler(tmp_path, "a")

    asyncio.run(scheduler.stop())
    scheduler.tick()

    assert spawned == []


def test_shutdown_terminates_the_worker(
    tmp_path: Path, spawned: list[_Process], monkeypatch: pytest.MonkeyPatch
) -> None:
    _collection(tmp_path, "a")
    monkeypatch.setattr(refresh, "TICK_SECONDS", 0.01)

    async def run() -> None:
        scheduler = _scheduler(tmp_path, "a")
        scheduler.start()
        while not spawned:
            await asyncio.sleep(0.01)
        await scheduler.stop()

    asyncio.run(asyncio.wait_for(run(), 10))

    assert spawned[0].terminated


# -- the server ---------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".indexed").mkdir(parents=True)
    repository = tmp_path / "repo"
    repository.mkdir()
    (repository / "indexed.toml").write_text(
        'version = 1\n\n[collections]\nuse = ["borrowed"]\n'
    )
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(repository)
    monkeypatch.delenv("INDEXED_WORKSPACE", raising=False)
    monkeypatch.setattr("indexed.core.engine.start_runtime", lambda path: None)
    return repository


def _enable(repo: Path) -> None:
    config = repo.parent / "home" / ".indexed" / "config.toml"
    config.write_text("[mcp]\nrefresh_enabled = true\nrefresh_interval = '2h'\n")


def test_gate_off_imports_and_starts_nothing(
    repo: Path, spawned: list[_Process], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("indexed.mcp.refresh", "indexed.mcp.refresh_worker"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    async def run() -> None:
        async with lifespan(mcp) as state:
            assert state["refresher"] is None
            await asyncio.sleep(0.05)

    asyncio.run(run())

    assert "indexed.mcp.refresh" not in sys.modules
    assert "indexed.mcp.refresh_worker" not in sys.modules
    assert spawned == []
    assert scope._scope_listener is None


def test_startup_definition_and_later_scopes_register(
    repo: Path, tmp_path: Path, spawned: list[_Process]
) -> None:
    _enable(repo)
    store = tmp_path / "home" / ".indexed" / "data" / "collections"
    other = tmp_path / "other"
    other.mkdir()
    (other / "indexed.toml").write_text(
        'version = 1\n\n[collections]\nuse = ["second"]\n'
    )

    async def run() -> None:
        async with lifespan(mcp) as state:
            refresher = state["refresher"]
            while refresher.interval_of(store, "borrowed") is None:
                await asyncio.sleep(0.01)
            assert refresher.interval_of(store, "borrowed") == 7200
            scope.scope_from_workspace(other, "test")
            assert refresher.interval_of(store, "second") == 7200
        assert scope._scope_listener is None

    asyncio.run(asyncio.wait_for(run(), 10))


def _pace(repository: Path, *sources: tuple[str, str]) -> None:
    repository.mkdir(exist_ok=True)
    tables = "".join(
        f'[sources.{name}]\ntype = "outline"\n{extra}\n' for name, extra in sources
    )
    (repository / "indexed.toml").write_text(
        f'version = 2\n{tables}[collections]\nuse = ["borrowed"]\n'
    )


def test_a_definition_sets_the_pace_or_turns_it_off(
    repo: Path, tmp_path: Path, spawned: list[_Process]
) -> None:
    store = tmp_path / "home" / ".indexed" / "data" / "collections"
    _pace(
        repo,
        ("paced", 'refresh = "30m"'),
        ("stopped", 'refresh = "off"'),
        ("plain", ""),
    )
    _collection(store, "paced", hours_old=1)
    _collection(store, "stopped", hours_old=100)
    scheduler = refresh.RefreshScheduler(2 * HOUR)

    scheduler.register_scope(scope.scope_from_workspace(repo, "test"))
    scheduler.tick()

    wanted = {
        name: scheduler.interval_of(store, name)
        for name in ("paced", "stopped", "plain", "borrowed")
    }
    assert wanted == {
        "paced": 1800,
        "stopped": None,
        "plain": 2 * HOUR,
        "borrowed": 2 * HOUR,
    }
    assert [p.name for p in spawned] == ["paced"]
    assert "--interval=1800" in spawned[0].argv

    _pace(tmp_path / "other", ("stopped", 'refresh = "6h"'))
    scheduler.register_scope(scope.scope_from_workspace(tmp_path / "other", "test"))
    assert scheduler.interval_of(store, "stopped") == 6 * HOUR


def test_a_definition_never_turns_refreshing_on(
    repo: Path, spawned: list[_Process]
) -> None:
    _pace(repo, ("paced", 'refresh = "5m"'))

    async def run() -> None:
        async with lifespan(mcp) as state:
            assert state["refresher"] is None
            scope.scope_from_workspace(repo, "test")

    asyncio.run(run())

    assert spawned == []


def test_a_broken_listener_never_fails_a_request(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_scope: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(scope, "_scope_listener", broken)

    assert scope.scope_from_workspace(repo, "test").selection.path.parent == repo


def test_a_spawn_that_fails_is_held_and_leaks_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _collection(tmp_path, "a")
    _collection(tmp_path, "b")
    attempts: list[Any] = []

    def popen(argv: list[str], **kwargs: Any) -> None:
        attempts.append((argv, kwargs["stdout"]))
        raise OSError("no more processes")

    monkeypatch.setattr(refresh.subprocess, "Popen", popen)
    scheduler = _scheduler(tmp_path, "a", "b")

    for _ in range(3):
        try:
            scheduler.tick()
        except OSError:
            pass

    assert [a[0][-2] for a in attempts] == ["--name=a", "--name=b"]
    assert all(output.closed for _, output in attempts)


def test_a_blocked_collection_waits_for_its_manifest_to_change(
    tmp_path: Path, spawned: list[_Process], monkeypatch: pytest.MonkeyPatch
) -> None:
    _collection(tmp_path, "a")
    monkeypatch.setattr(refresh, "SKIP_HOLD_SECONDS", 0)
    scheduler = _scheduler(tmp_path, "a")
    scheduler.tick()
    spawned[0].returncode = 4

    scheduler.tick()
    scheduler.tick()
    assert len(spawned) == 1

    _collection(tmp_path, "a", hours_old=3)  # rebuilt, or updated by hand
    scheduler.tick()
    assert len(spawned) == 2


def test_worker_output_is_logged_without_credentials(
    tmp_path: Path, spawned: list[_Process], monkeypatch: pytest.MonkeyPatch
) -> None:
    _collection(tmp_path, "a")
    monkeypatch.setenv("JIRA_TOKEN", "very-secret-token")
    scheduler = _scheduler(tmp_path, "a")
    scheduler.tick()
    spawned[0].kwargs["stderr"].write(
        b"x" * 5000 + b"\nfor https://u:pw@h.example/?sig=1 very-secret-token\n"
    )
    spawned[0].returncode = 1
    logged: list[str] = []
    sink = logger.add(logged.append, format="{message}")
    try:
        scheduler.tick()
    finally:
        logger.remove(sink)

    text = "".join(logged)
    assert [word for word in text.split() if "://" in word] == ["https://h.example/"]
    for secret in ("very-secret-token", "u:pw", "sig=1"):
        assert secret not in text
