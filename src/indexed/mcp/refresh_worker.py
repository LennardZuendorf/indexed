"""Refresh one collection in a process of its own.

``python -m indexed.mcp.refresh_worker --collections-path P --name N --interval S``
exits 0 when it refreshed, 3 when there was nothing to do (not due or busy), 4 when
the collection cannot be refreshed as it is and 1 when it failed. A failure is recorded in the collection's sidecar,
which also holds back the next attempt.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from indexed.cli.composition import refresh_blocker, refresh_wiring
from indexed.core import engine, refresh_state
from indexed.core.collection_guard import collection_guard
from indexed.utils.publish_lock import holds_publication_lock
from indexed.utils.strict_reads import strict_reads

REFRESHED, FAILED, SKIPPED, BLOCKED = 0, 1, 3, refresh_state.BLOCKED_EXIT

DEADLINE_SECONDS = 30 * 60
#: A stop that lands on a publication is tried again after this long.
_DEFER_SECONDS = 0.1
#: Time to unwind after a stop, before the process is ended outright.
_UNWIND_SECONDS = 10


class Stopped(SystemExit):
    """The worker must end now. ``SystemExit``, so no ``except Exception`` eats it."""

    def __init__(self, *, deadline: bool) -> None:
        super().__init__(FAILED)
        self.deadline = deadline


def _nothing(_deadline: bool) -> None:
    pass


class Stopper:
    """Turns the deadline and termination signals into :class:`Stopped`.

    Neither interrupts a publication: a kill between its two renames would leave no
    collection directory. Signal handlers run on the main thread, which publishes.
    """

    def __init__(self, deadline_s: float = DEADLINE_SECONDS) -> None:
        self.deadline_s = deadline_s
        #: Records the outcome when the process is ended outright.
        self.on_abandon: Callable[[bool], None] = _nothing
        #: ``None`` until a stop was asked for, then whether it was the deadline.
        self.deadline: bool | None = None
        self._raised = False

    def install(self) -> None:
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM):
            signal.signal(number, self._handle)
        signal.setitimer(signal.ITIMER_REAL, self.deadline_s)

    def _handle(self, number: int, _frame: Any) -> None:
        alarm = number == signal.SIGALRM
        if self.deadline is None:
            self.deadline = alarm
        if holds_publication_lock():
            signal.setitimer(signal.ITIMER_REAL, _DEFER_SECONDS)
        elif not self._raised:
            self._raised = True
            signal.setitimer(signal.ITIMER_REAL, _UNWIND_SECONDS)
            raise Stopped(deadline=self.deadline)
        elif alarm:  # something is still hanging on
            self.on_abandon(self.deadline)
            os._exit(FAILED)


#: Set by :func:`main`; tests of :func:`refresh` install their own.
_stopper: Stopper | None = None


def _say(name: str, message: str) -> None:
    print(f"refresh of '{name}': {message}", file=sys.stderr, flush=True)


def _due(
    collections_path: Path, name: str, interval_s: float
) -> "tuple[refresh_state.CollectionStamp, refresh_state.RefreshState | None] | None":
    stamp = refresh_state.read_stamp(collections_path, name)
    if stamp is None:
        return None
    state = refresh_state.read_state(collections_path, name, stamp.created_time)
    now = datetime.now(timezone.utc)
    if not refresh_state.is_due(now, stamp.updated_time, interval_s, state):
        return None
    return stamp, refresh_state.current(state, stamp.updated_time)


def refresh(collections_path: Path, name: str, interval_s: float) -> int:
    """Refresh ``name`` if it is due, can be, and nobody else is writing it."""
    found = _due(collections_path, name, interval_s)
    if found is None:
        _say(name, "not due")
        return SKIPPED
    reason = refresh_blocker(name, collections_path, found[0].reader)
    if reason:
        _say(name, f"skipped: {reason}")
        return BLOCKED
    wiring = refresh_wiring()
    try:
        with collection_guard(collections_path / name, blocking=False):
            return _refresh_held(collections_path, name, interval_s, wiring)
    except BlockingIOError:
        _say(name, "another process is writing it")
        return SKIPPED


def _refresh_held(
    collections_path: Path, name: str, interval_s: float, wiring: dict[str, Any]
) -> int:
    """The update itself. Nothing slow before it: a search may need this guard."""
    found = _due(collections_path, name, interval_s)
    if found is None:
        _say(name, "not due")
        return SKIPPED
    stamp, previous = found
    # A rebuild may have finished since the check before the guard.
    reason = refresh_blocker(name, collections_path, stamp.reader)
    if reason:
        _say(name, f"skipped: {reason}")
        return BLOCKED
    attempt = refresh_state.record_attempt(
        previous, stamp.created_time, interval_s, datetime.now(timezone.utc)
    )

    def failed(message: str) -> None:
        refresh_state.write_state(
            collections_path, name, refresh_state.with_error(attempt, message)
        )
        _say(name, refresh_state.redact(message))

    def stopped(deadline: bool) -> None:
        if deadline:
            failed("did not finish within its time limit")
        elif previous is None:  # a shutdown says nothing about the source
            refresh_state.remove_state(collections_path, name)
        else:
            refresh_state.write_state(collections_path, name, previous)

    config = engine.SourceConfig.model_validate(
        {"name": name, "type": stamp.source_type, "base_url_or_path": ""}
    )
    # Held around the whole attempt, so status reads do not call it a failure.
    with refresh_state.attempting(collections_path, name):
        try:
            # Recorded first, so a crash backs off too and cannot starve other collections.
            refresh_state.write_state(collections_path, name, attempt)
            if _stopper is not None:
                _stopper.on_abandon = stopped
            with strict_reads():
                engine.update(
                    [config], collections_path=str(collections_path), **wiring
                )
            refresh_state.remove_state(collections_path, name)
            return REFRESHED
        except Stopped as stop:
            stopped(stop.deadline)
            raise
        except Exception as exc:  # noqa: BLE001 - every failure is recorded
            if _stopper is not None and _stopper.deadline is not None:
                stopped(_stopper.deadline)  # a library turned the stop into an error
            else:
                failed(str(exc))
            return FAILED
        finally:
            # The outcome is recorded: a late signal must not overwrite it.
            if _stopper is not None:
                _stopper.on_abandon = _nothing


def main(argv: list[str] | None = None) -> int:
    global _stopper
    parser = argparse.ArgumentParser(description="Refresh one collection.")
    parser.add_argument("--collections-path", type=Path, required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--interval", type=float, required=True)
    args = parser.parse_args(argv)

    from indexed.utils import bootstrap_logging

    bootstrap_logging(level="WARNING")
    _stopper = Stopper()
    _stopper.install()
    try:
        return refresh(args.collections_path, args.name, args.interval)
    except Stopped:
        sys.stderr.flush()
        # A hung request's thread would otherwise keep the process alive.
        os._exit(FAILED)
    except Exception as exc:  # noqa: BLE001 - e.g. a config file that cannot be read
        _say(args.name, refresh_state.redact(str(exc)))
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
