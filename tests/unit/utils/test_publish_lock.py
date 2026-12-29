"""The publication lock: readers share it, a swap excludes them (background-refresh/2)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from indexed.utils import publish_lock
from indexed.utils.publish_lock import LOCK_DIRECTORY, publishing, reading

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(os.name != "posix", reason="Windows takes no lock"),
]
WAIT = 10.0  # generous: only a broken lock ever reaches it
HELD = 0.2  # long enough to see that a call is blocked


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    path = tmp_path / "docs"
    path.mkdir()
    return path


def _spawn(work: Callable[[], None]) -> threading.Event:
    """Run ``work`` in a daemon thread, so a deadlock fails instead of hanging."""
    done = threading.Event()

    def run() -> None:
        work()
        done.set()

    threading.Thread(target=run, daemon=True).start()
    return done


def _enter(lock: Callable[[Path], object], path: Path) -> threading.Event:
    def work() -> None:
        with lock(path):  # type: ignore[attr-defined]
            pass

    return _spawn(work)


@pytest.fixture
def child(docs: Path) -> Iterator[Callable[[str], subprocess.Popen[str]]]:
    """Start a process that takes ``lock`` on ``docs`` and holds it."""
    started: list[subprocess.Popen[str]] = []

    def start(lock: str) -> subprocess.Popen[str]:
        code = (
            "import sys, time; from pathlib import Path;"
            f"from indexed.utils.publish_lock import {lock} as lock\n"
            "with lock(Path(sys.argv[1])):\n"
            "    print('held', flush=True); time.sleep(60)"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", code, str(docs)], stdout=subprocess.PIPE, text=True
        )
        started.append(process)
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "held"
        return process

    yield start
    for process in started:
        process.kill()
        process.wait(timeout=WAIT)


def test_readers_share(docs: Path, child) -> None:
    child("reading")
    with reading(docs):
        assert _enter(reading, docs).wait(WAIT)


@pytest.mark.parametrize(
    ("holder", "other"), [(publishing, reading), (reading, publishing)]
)
def test_a_publisher_excludes_readers_both_ways(docs: Path, holder, other) -> None:
    with holder(docs):
        entered = _enter(other, docs)
        assert not entered.wait(HELD)
    assert entered.wait(WAIT)


@pytest.mark.parametrize(
    ("holder", "other"), [("publishing", reading), ("reading", publishing)]
)
def test_a_killed_holder_frees_the_lock(docs: Path, child, holder, other) -> None:
    process = child(holder)
    entered = _enter(other, docs)
    assert not entered.wait(HELD)
    process.kill()
    assert entered.wait(WAIT)


def test_overlapping_readers_do_not_starve_a_publisher(docs: Path) -> None:
    stop = threading.Event()
    active = threading.Semaphore(0)

    def read_for_ever() -> None:
        active.release()
        while not stop.is_set():
            with reading(docs):
                time.sleep(0.02)

    readers = [_spawn(read_for_ever) for _ in range(4)]
    for _ in readers:
        assert active.acquire(timeout=WAIT)
    try:
        for _ in range(5):
            assert _enter(publishing, docs).wait(WAIT)
    finally:
        stop.set()
    assert all(reader.wait(WAIT) for reader in readers)


def test_a_nested_read_behind_a_waiting_publisher_does_not_deadlock(docs: Path) -> None:
    published: list[threading.Event] = []

    def nested() -> None:
        with reading(docs):
            published.append(_enter(publishing, docs))
            assert not published[0].wait(HELD)
            with reading(docs):
                pass
            assert not published[0].is_set()  # the outer hold survived

    assert _spawn(nested).wait(WAIT)
    assert published[0].wait(WAIT)


def test_a_waiting_publisher_holds_back_new_readers(docs: Path) -> None:
    with reading(docs):
        publisher = _enter(publishing, docs)
        assert not publisher.wait(HELD)
        late = _enter(reading, docs)
        assert not late.wait(HELD)
    assert publisher.wait(WAIT) and late.wait(WAIT)


def test_another_thread_does_not_inherit_the_hold(docs: Path) -> None:
    import asyncio

    entered = threading.Event()

    def read() -> None:
        with reading(docs):
            entered.set()

    async def main() -> None:
        with publishing(docs):
            # to_thread copies context variables, which must not carry the hold.
            task = asyncio.create_task(asyncio.to_thread(read))
            await asyncio.sleep(HELD)
            assert not entered.is_set()
        await asyncio.wait_for(task, WAIT)

    asyncio.run(main())
    assert entered.is_set()


def test_misuse_that_could_deadlock_raises(docs: Path) -> None:
    other = docs.with_name("other")
    other.mkdir()
    with reading(docs):
        with pytest.raises(RuntimeError, match="while holding"):
            with publishing(docs):
                pass
        with pytest.raises(RuntimeError, match="while holding"):
            with reading(other):
                pass
    # Neither refusal leaves anything held.
    assert _enter(publishing, docs).wait(WAIT)
    with publishing(docs), reading(docs):
        pass


def test_case_aliases_share_a_lock_and_names_do_not(docs: Path) -> None:
    other = docs.with_name("other")
    other.mkdir()
    with publishing(docs):
        alias = _enter(reading, docs.with_name("DOCS"))
        assert not alias.wait(HELD)
        assert _enter(reading, other).wait(WAIT)
    assert alias.wait(WAIT)


def test_a_store_without_lock_files_still_reads(docs: Path, monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise PermissionError("read-only store")

    monkeypatch.setattr(publish_lock.os, "open", refuse)
    monkeypatch.setattr(Path, "mkdir", refuse)
    with reading(docs), reading(docs):
        pass
    with pytest.raises(PermissionError):
        with publishing(docs):
            pass


def test_reading_an_absent_collection_writes_nothing(tmp_path: Path) -> None:
    with reading(tmp_path / "typo"):
        pass
    with reading(tmp_path / "no-store" / "typo"):
        pass
    assert list(tmp_path.iterdir()) == []


def test_a_linked_lock_directory_is_not_followed(docs: Path) -> None:
    elsewhere = docs.with_name("elsewhere")
    elsewhere.mkdir()
    docs.with_name(LOCK_DIRECTORY).symlink_to(elsewhere, target_is_directory=True)
    with reading(docs):
        pass
    with pytest.raises(OSError):
        with publishing(docs):
            pass
    assert list(elsewhere.iterdir()) == []


def test_windows_takes_nothing(docs: Path, monkeypatch) -> None:
    monkeypatch.setattr(publish_lock, "_POSIX", False)
    with publishing(docs), reading(docs.with_name("other")):
        pass
    assert not docs.with_name(LOCK_DIRECTORY).exists()


def _become_someone_else(monkeypatch: pytest.MonkeyPatch) -> None:
    other = os.geteuid() + 1
    monkeypatch.setattr(os, "geteuid", lambda: other)


def test_a_reader_that_does_not_own_the_store_creates_nothing(
    docs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its files would shut the owner out for good (``sudo indexed index search``)."""
    lock_dir = docs.with_name(LOCK_DIRECTORY)
    with monkeypatch.context() as patch:
        _become_someone_else(patch)
        with reading(docs):
            pass
        assert not lock_dir.exists()
        lock_dir.mkdir()  # as the collection guard leaves it
        with reading(docs):
            pass
    assert list(lock_dir.iterdir()) == []
    with reading(docs):  # the owner does create them
        pass
    assert {path.suffix for path in lock_dir.iterdir()} == {".gate", ".data"}


def test_a_reader_that_does_not_own_the_store_uses_existing_locks(
    docs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with publishing(docs):
        _become_someone_else(monkeypatch)
        entered = _enter(reading, docs)
        assert not entered.wait(HELD)
    assert entered.wait(WAIT)


@pytest.mark.parametrize("lock", [reading, publishing])
def test_the_gate_is_created_last(docs: Path, monkeypatch, lock) -> None:
    """Who finds the gate can rely on the data lock."""
    created: list[str] = []
    real = os.open

    def recording(path, flags, *args):
        if flags & os.O_CREAT and not Path(path).exists():
            created.append(Path(path).suffix)
        return real(path, flags, *args)

    monkeypatch.setattr(publish_lock.os, "open", recording)
    with lock(docs):
        pass
    assert created == [".data", ".gate"]
