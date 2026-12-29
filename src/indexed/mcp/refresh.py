"""The server's refresh scheduler: tracks served collections and spawns workers.

Imported only when refreshing is on. It imports no engine or connector module:
every fetch happens in :mod:`indexed.mcp.refresh_worker`, one at a time.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from loguru import logger

from indexed.config.store import credential_environment
from indexed.core import refresh_state

from . import scope as scope_module

TICK_SECONDS = 30.0
#: Before a collection that a worker left due is tried again.
SKIP_HOLD_SECONDS = 300.0
_STOP_WAIT_SECONDS = 10
#: ``-I`` ignores ``PYTHON*`` variables and keeps the working directory off the path.
WORKER = ("-I", "-m", "indexed.mcp.refresh_worker")
_OUTPUT_BYTES = 64 * 1024

_Key = tuple[Path, str]


class RefreshScheduler:
    """Collections of every scope served so far, and the one running worker."""

    def __init__(self, default_interval: float) -> None:
        self.default_interval = default_interval
        # Scopes are resolved in worker threads.
        self._lock = threading.Lock()
        #: Per collection, the interval each definition asks for; ``None`` is off.
        self._wanted: dict[_Key, dict[Path, float | None]] = {}
        self._last_spawn: dict[_Key, float] = {}
        self._held_until: dict[_Key, float] = {}
        #: The manifest times of a collection a worker could not refresh.
        self._blocked: dict[_Key, tuple[str, str]] = {}
        self._worker: tuple[_Key, subprocess.Popen[bytes], IO[bytes]] | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    # -- registry ----------------------------------------------------------

    def register(
        self,
        definition: Path,
        collections_path: Path,
        intervals: Mapping[str, float | None],
    ) -> None:
        """Replace what ``definition`` asks for."""
        with self._lock:
            for wanted in self._wanted.values():
                wanted.pop(definition, None)
            for name, interval in intervals.items():
                entry = self._wanted.setdefault((collections_path, name), {})
                entry[definition] = interval

    def register_scope(self, scope: scope_module.RequestScope) -> None:
        # A whole-store fallback asks for no refresh.
        if scope.selection is None:
            return
        declared = dict(scope.selection.refresh)
        intervals: dict[str, float | None] = {}
        for name in scope.selection.scope:
            asked = declared.get(name, self.default_interval)
            intervals[name] = None if asked == "off" else asked
        self.register(scope.selection.path, scope.collections_path, intervals)

    def interval_of(self, collections_path: Path, name: str) -> float | None:
        """The shortest interval any definition asks for; ``None`` when off."""
        with self._lock:
            wanted = self._wanted.get((collections_path, name), {})
            asked = [value for value in wanted.values() if value is not None]
        return min(asked, default=None)

    # -- ticking -----------------------------------------------------------

    def tick(self) -> None:
        """Reap the worker and, when none runs, start the next due one."""
        if self._worker is not None and not self._reap():
            return
        with self._lock:
            keys = list(self._wanted)
        now = time.monotonic()
        for key in sorted(keys, key=lambda k: (self._last_spawn.get(k, 0.0), k[1])):
            interval = self.interval_of(*key)
            if interval is None or now < self._held_until.get(key, 0.0):
                continue
            if self._is_due(key, interval):
                self._spawn(key, interval)
                return

    def _is_due(self, key: _Key, interval: float) -> bool:
        stamp = refresh_state.read_stamp(*key)
        # Local folders are the watcher's.
        if stamp is None or stamp.source_type == "localFiles":
            return False
        if self._blocked.get(key) == (stamp.created_time, stamp.updated_time):
            return False
        state = refresh_state.read_state(*key, stamp.created_time)
        return refresh_state.is_due(
            datetime.now(timezone.utc), stamp.updated_time, interval, state
        )

    def _spawn(self, key: _Key, interval: float) -> None:
        with self._lock:
            # A tick still running in its thread must not outlive ``stop``.
            if self._stopped:
                return
            now = time.monotonic()
            # Set first: a spawn that fails must not be retried at every tick.
            self._last_spawn[key] = now
            self._held_until[key] = now + SKIP_HOLD_SECONDS
            self._worker = key, *self._start_worker(key, interval)
            del self._held_until[key]

    def _start_worker(
        self, key: _Key, interval: float
    ) -> tuple[subprocess.Popen[bytes], IO[bytes]]:
        collections_path, name = key
        output = tempfile.TemporaryFile()
        try:
            # A new session keeps a terminal's signals off a publication. The
            # protocol owns this process's streams, and nothing may prompt. A
            # repository's ``.env`` and files must not reach the process.
            process = subprocess.Popen(
                [
                    sys.executable,
                    *WORKER,
                    f"--collections-path={collections_path}",
                    f"--name={name}",
                    f"--interval={interval}",
                ],
                env=credential_environment(),
                cwd="/",
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                start_new_session=True,
            )
        except BaseException:
            output.close()
            raise
        return process, output

    def _reap(self) -> bool:
        assert self._worker is not None
        key, process, output = self._worker
        code = process.poll()
        if code is None:
            return False
        self._worker = None
        with output:
            output.seek(max(0, output.seek(0, 2) - _OUTPUT_BYTES))
            said = output.read().decode("utf-8", "replace")
        # Redacted before it is cut, so that no secret is cut in half.
        said = refresh_state.redact(said, limit=None)[-2000:]
        quiet = (0, 3, refresh_state.BLOCKED_EXIT)
        log = logger.debug if code in quiet else logger.warning
        log("Refresh of '{}' ended with code {}: {}", key[1], code, said)
        if code == refresh_state.BLOCKED_EXIT:
            stamp = refresh_state.read_stamp(*key)
            if stamp is not None:
                self._blocked[key] = stamp.created_time, stamp.updated_time
        interval = self.interval_of(*key)
        # Still due: it had nothing to do, or died before it could record why.
        if interval is not None and self._is_due(key, interval):
            self._held_until[key] = time.monotonic() + SKIP_HOLD_SECONDS
        return True

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        scope_module.set_scope_listener(self.register_scope)
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        try:
            await asyncio.to_thread(scope_module.startup_scope)
        except Exception as exc:  # noqa: BLE001 - requests name their own scope
            logger.debug("No startup workspace to refresh: {}", exc)
        while True:
            await asyncio.sleep(TICK_SECONDS)
            try:
                await asyncio.to_thread(self.tick)
            except Exception as exc:  # noqa: BLE001 - try again at the next tick
                logger.warning("Refresh scheduling failed: {}", exc)

    async def stop(self) -> None:
        """Stop ticking and ask the worker to end. It is never killed: it may be
        publishing, and it has a time limit of its own."""
        scope_module.set_scope_listener(None)
        with self._lock:
            self._stopped = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._worker is None:
            return
        _, process, output = self._worker
        if process.poll() is None:
            process.terminate()
            try:
                await asyncio.to_thread(process.wait, _STOP_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                logger.warning("The refresh worker is still finishing")
        output.close()


def start_refresh(default_interval: float) -> Any:
    """Create and start the scheduler of this server."""
    scheduler = RefreshScheduler(default_interval)
    scheduler.start()
    return scheduler
