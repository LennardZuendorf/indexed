"""One refresh of one collection: what is skipped, recorded and deferred."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from indexed.core import engine, refresh_state
from indexed.core.collection_guard import collection_guard
from indexed.core.v2.sync import SyncState
from indexed.mcp import refresh_worker as worker
from indexed.utils.publish_lock import publishing
from indexed.utils.strict_reads import strict_reads_enabled

HOUR = 3600.0

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="refresh is off on Windows"
)


def _collection(
    base: Path, *, reader: dict | None = None, hours_old: float = 2, synced: bool = True
) -> Path:
    directory = base / "docs"
    directory.mkdir(parents=True, exist_ok=True)
    updated = datetime.now(timezone.utc) - timedelta(hours=hours_old)
    (directory / "manifest.json").write_text(
        json.dumps(
            {
                "version": "2",
                "createdTime": "c1",
                "updatedTime": updated.isoformat(),
                "reader": reader or {"type": "jira"},
                "engine": {"embedding": {"model": "m"}},
            }
        )
    )
    if synced:
        SyncState().save(directory)
    return directory


@pytest.fixture
def updates(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace the update itself and record what surrounded each call."""
    calls: list[dict[str, Any]] = []

    def update(configs: list, **kwargs: Any) -> None:
        base = Path(kwargs["collections_path"])
        calls.append(
            {
                "name": configs[0].name,
                "strict": strict_reads_enabled(),
                "attempt": refresh_state.read_state(base, "docs", "c1"),
                "allow_deletions": kwargs.get("allow_deletions", False),
            }
        )

    monkeypatch.setattr(engine, "update", update)
    return calls


def test_a_due_collection_is_updated_strictly_after_the_attempt_is_recorded(
    tmp_path: Path, updates: list
) -> None:
    _collection(tmp_path)

    assert worker.refresh(tmp_path, "docs", HOUR) == worker.REFRESHED

    (call,) = updates
    assert call["strict"] and not call["allow_deletions"]
    assert call["attempt"].consecutive_failures == 1
    assert not refresh_state.state_path(tmp_path, "docs").exists()
    assert not strict_reads_enabled()


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"hours_old": 0.5}, "not due"),
        ({"synced": False}, "indexed index update docs"),
        ({"reader": {"type": "localFiles"}}, "watching"),
        ({"reader": {"type": "confluence"}}, "attachment setting"),
    ],
)
def test_skips_and_says_why(
    tmp_path: Path,
    updates: list,
    capsys: pytest.CaptureFixture[str],
    kwargs: dict,
    reason: str,
) -> None:
    _collection(tmp_path, **kwargs)

    code = worker.SKIPPED if reason == "not due" else worker.BLOCKED
    assert worker.refresh(tmp_path, "docs", HOUR) == code

    assert updates == []
    assert reason in capsys.readouterr().err
    assert not refresh_state.state_path(tmp_path, "docs").exists()


def test_a_checkout_managed_collection_is_skipped(
    tmp_path: Path, updates: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    _collection(tmp_path)
    monkeypatch.setattr(
        "indexed.config.checkout_generations.is_managed", lambda path: True
    )

    assert worker.refresh(tmp_path, "docs", HOUR) == worker.BLOCKED
    assert updates == []


def test_a_missing_collection_is_skipped(tmp_path: Path, updates: list) -> None:
    assert worker.refresh(tmp_path, "docs", HOUR) == worker.SKIPPED
    assert not (tmp_path / "docs").exists()


def test_a_busy_collection_is_left_alone(tmp_path: Path, updates: list) -> None:
    directory = _collection(tmp_path)

    # Another process is simulated by a second open file description.
    import fcntl

    with collection_guard(directory):
        pass
    (lock,) = (tmp_path / ".indexed-locks").iterdir()
    with lock.open("r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert worker.refresh(tmp_path, "docs", HOUR) == worker.SKIPPED

    assert updates == []


def test_due_is_checked_again_under_the_guard(
    tmp_path: Path, updates: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    _collection(tmp_path)
    real = worker.collection_guard

    def refreshed_meanwhile(*paths: Path, **kwargs: Any) -> Any:
        _collection(tmp_path, hours_old=0)
        return real(*paths, **kwargs)

    monkeypatch.setattr(worker, "collection_guard", refreshed_meanwhile)

    assert worker.refresh(tmp_path, "docs", HOUR) == worker.SKIPPED
    assert updates == []


def test_a_failure_is_recorded_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _collection(tmp_path)
    monkeypatch.setenv("JIRA_TOKEN", "very-secret-token")

    def update(*_: Any, **__: Any) -> None:
        raise RuntimeError("401 for very-secret-token\ncheck JIRA_TOKEN")

    monkeypatch.setattr(engine, "update", update)

    assert worker.refresh(tmp_path, "docs", HOUR) == worker.FAILED
    assert worker.refresh(tmp_path, "docs", HOUR) == worker.SKIPPED  # backed off

    state = refresh_state.read_state(tmp_path, "docs", "c1")
    assert state is not None
    assert state.consecutive_failures == 1
    assert state.error == "401 for *** check JIRA_TOKEN"


@pytest.mark.parametrize("failed_before", [False, True])
def test_a_running_refresh_is_not_reported_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_before: bool
) -> None:
    _collection(tmp_path, hours_old=48)
    if failed_before:
        earlier = refresh_state.record_attempt(
            None, "c1", HOUR, datetime.now(timezone.utc) - timedelta(days=1)
        )
        refresh_state.write_state(
            tmp_path, "docs", refresh_state.with_error(earlier, "401")
        )
    seen: list[Any] = []

    def update(*_: Any, **__: Any) -> None:
        seen.append(refresh_state.history(tmp_path, "docs"))
        raise RuntimeError("boom")

    monkeypatch.setattr(engine, "update", update)

    worker.refresh(tmp_path, "docs", HOUR)

    assert seen == [None]
    failure = refresh_state.history(tmp_path, "docs")
    assert failure is not None
    assert failure["error"] == "boom"


_HANGING_WORKER = """
import sys, time
from pathlib import Path
from indexed.core import engine
from indexed.mcp import refresh_worker

def update(*_, **__):
    print("fetching", flush=True)
    time.sleep(60)

engine.update = update
refresh_worker.refresh(Path(sys.argv[1]), "docs", 3600.0)
"""


def test_a_killed_worker_is_reported_and_backs_off(tmp_path: Path) -> None:
    _collection(tmp_path)
    process = subprocess.Popen(
        [sys.executable, "-c", _HANGING_WORKER, str(tmp_path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline() == "fetching\n"
        assert refresh_state.history(tmp_path, "docs") is None
    finally:
        process.kill()
        process.communicate()

    failure = refresh_state.history(tmp_path, "docs")
    assert failure is not None
    assert failure["consecutive_failures"] == 1
    assert failure["error"] == "interrupted before it finished"
    assert worker.refresh(tmp_path, "docs", HOUR) == worker.SKIPPED


@pytest.fixture
def stopper() -> Iterator[worker.Stopper]:
    handled = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM)
    before = {number: signal.getsignal(number) for number in handled}
    stopper = worker.Stopper(deadline_s=60)
    stopper.install()
    try:
        yield stopper
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        for number, handler in before.items():
            signal.signal(number, handler)


def _spin(seconds: float) -> None:
    end = datetime.now() + timedelta(seconds=seconds)
    while datetime.now() < end:
        pass


def test_terminate_waits_for_the_publication(
    tmp_path: Path, stopper: worker.Stopper
) -> None:
    reached = False
    with pytest.raises(worker.Stopped) as stopped:
        with publishing(tmp_path / "docs"):
            os.kill(os.getpid(), signal.SIGTERM)
            _spin(0.3)
            reached = True
        _spin(1)

    assert reached
    assert not stopped.value.deadline


def test_shutdown_restores_the_previous_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopper: worker.Stopper
) -> None:
    _collection(tmp_path, hours_old=48)
    earlier = refresh_state.record_attempt(
        None, "c1", HOUR, datetime.now(timezone.utc) - timedelta(days=1)
    )
    refresh_state.write_state(tmp_path, "docs", earlier)

    def update(*_: Any, **__: Any) -> None:
        os.kill(os.getpid(), signal.SIGTERM)
        _spin(1)

    monkeypatch.setattr(engine, "update", update)

    with pytest.raises(worker.Stopped):
        worker.refresh(tmp_path, "docs", HOUR)

    assert refresh_state.read_state(tmp_path, "docs", "c1") == earlier


def test_the_deadline_counts_as_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopper: worker.Stopper
) -> None:
    _collection(tmp_path)

    def update(*_: Any, **__: Any) -> None:
        signal.setitimer(signal.ITIMER_REAL, 0.05)
        _spin(1)

    monkeypatch.setattr(engine, "update", update)

    with pytest.raises(worker.Stopped):
        worker.refresh(tmp_path, "docs", HOUR)

    state = refresh_state.read_state(tmp_path, "docs", "c1")
    assert state is not None
    assert state.consecutive_failures == 1
    assert "did not finish" in state.error


@pytest.mark.parametrize(
    ("number", "kept"), [(signal.SIGALRM, "did not finish"), (signal.SIGTERM, None)]
)
def test_an_abandoned_worker_keeps_a_deadline_but_not_a_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stopper: worker.Stopper,
    number: int,
    kept: str | None,
) -> None:
    """An update that swallows the stop and hangs on is ended by the backstop."""
    _collection(tmp_path)
    monkeypatch.setattr(worker, "_stopper", stopper)
    ended: list[int] = []
    monkeypatch.setattr(worker.os, "_exit", ended.append)

    def update(*_: Any, **__: Any) -> None:
        try:
            os.kill(os.getpid(), number)
            _spin(1)
        except worker.Stopped:
            pass
        os.kill(os.getpid(), signal.SIGALRM)
        _spin(0.1)
        state = refresh_state.read_state(tmp_path, "docs", "c1")
        assert (state and state.error) == (
            "did not finish within its time limit" if kept else None
        )

    monkeypatch.setattr(engine, "update", update)

    worker.refresh(tmp_path, "docs", HOUR)

    assert ended == [worker.FAILED]


def test_a_swallowed_stop_followed_by_an_error_is_still_a_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopper: worker.Stopper
) -> None:
    _collection(tmp_path)
    monkeypatch.setattr(worker, "_stopper", stopper)

    def update(*_: Any, **__: Any) -> None:
        try:
            os.kill(os.getpid(), signal.SIGALRM)
            _spin(1)
        except worker.Stopped:
            raise RuntimeError("something else") from None

    monkeypatch.setattr(engine, "update", update)

    assert worker.refresh(tmp_path, "docs", HOUR) == worker.FAILED

    state = refresh_state.read_state(tmp_path, "docs", "c1")
    assert state is not None
    assert state.error == "did not finish within its time limit"


@pytest.mark.parametrize("fails", [False, True])
def test_a_late_alarm_cannot_undo_a_recorded_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stopper: worker.Stopper,
    fails: bool,
) -> None:
    _collection(tmp_path)
    monkeypatch.setattr(worker, "_stopper", stopper)

    def update(*_: Any, **__: Any) -> None:
        if fails:
            raise RuntimeError("boom")

    monkeypatch.setattr(engine, "update", update)
    worker.refresh(tmp_path, "docs", HOUR)
    recorded = refresh_state.read_state(tmp_path, "docs", "c1")

    stopper.on_abandon(False)

    assert refresh_state.read_state(tmp_path, "docs", "c1") == recorded


def test_the_sync_state_is_checked_again_under_the_guard(
    tmp_path: Path, updates: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _collection(tmp_path)
    real = worker.collection_guard

    def rebuilt_meanwhile(*paths: Path, **kwargs: Any) -> Any:
        (directory / "sync_state.json").unlink()
        return real(*paths, **kwargs)

    monkeypatch.setattr(worker, "collection_guard", rebuilt_meanwhile)

    assert worker.refresh(tmp_path, "docs", HOUR) == worker.BLOCKED
    assert updates == []
