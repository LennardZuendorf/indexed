"""When a collection is due for a refresh, and what the last attempts did.

Failures are kept in ``<collections>/.indexed-refresh/<name>.json``, outside the
collection so that a swap does not drop them. Success is not stored: the
manifest's ``updatedTime`` is its only record. An attempt is stored as a failure
before it runs; the lock of :func:`attempting` tells a running one from a dead one.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from indexed.utils.publish_lock import reading
from indexed.utils.strict_reads import bare_url

#: Worker exit code: this collection cannot be refreshed as it is now.
BLOCKED_EXIT = 4

STATE_DIRECTORY = ".indexed-refresh"
MAX_DELAY_SECONDS = 86400
_ERROR_LENGTH = 300
_UNFINISHED = "interrupted before it finished"


@dataclass(frozen=True)
class RefreshState:
    """The unfinished or failed attempts since the last success."""

    created_time: str
    last_attempt_at: str
    consecutive_failures: int
    next_attempt_at: str
    error: str = ""


@dataclass(frozen=True)
class CollectionStamp:
    """What a manifest says that refreshing depends on."""

    created_time: str
    updated_time: str
    reader: Mapping[str, Any]

    @property
    def source_type(self) -> str:
        return str(self.reader.get("type") or "")


def _parse_time(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def next_delay(interval_s: float, failures: int) -> float:
    """The wait after failure number ``failures``, at most a day."""
    # The exponent is capped so that a long-dead source cannot overflow a float.
    return min(interval_s * 2 ** min(failures, 32), MAX_DELAY_SECONDS)


def current(
    state: RefreshState | None, updated_time: object = None
) -> RefreshState | None:
    """``state``, unless a success newer than its attempt has cleared it."""
    if state is None:
        return None
    updated = _parse_time(updated_time)
    attempted = _parse_time(state.last_attempt_at)
    if updated and attempted and updated > attempted:
        return None
    return state


def is_due(
    now: datetime,
    updated_time: object,
    interval_s: float,
    state: RefreshState | None,
) -> bool:
    """Whether to refresh now. An unknown last update counts as long ago."""
    updated = _parse_time(updated_time)
    if updated and now < updated + timedelta(seconds=interval_s):
        return False
    state = current(state, updated_time)
    retry_at = _parse_time(state.next_attempt_at) if state else None
    return retry_at is None or now >= retry_at


def record_attempt(
    state: RefreshState | None,
    created_time: str,
    interval_s: float,
    now: datetime,
) -> RefreshState:
    """The state of an attempt that starts now, counted as failed until it succeeds."""
    failures = (state.consecutive_failures if state else 0) + 1
    retry_at = now + timedelta(seconds=next_delay(interval_s, failures))
    return RefreshState(
        created_time=created_time,
        last_attempt_at=now.isoformat(),
        consecutive_failures=failures,
        next_attempt_at=retry_at.isoformat(),
        error=_UNFINISHED,
    )


_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.IGNORECASE)
_SECRET_VARIABLE = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|KEY|AUTH|CREDENTIAL")
_SECRET_TEXT = re.compile(
    r"(?:(?<=Bearer )|(?<=Basic ))[A-Za-z0-9._~+/=-]{6,}"
    r"|(?:gh[opusr]|github_pat|ATATT|secret|ntn|ol_api)_?[A-Za-z0-9_=-]{16,}"
)


def redact(
    message: str,
    environ: Mapping[str, str] | None = None,
    *,
    limit: int | None = _ERROR_LENGTH,
) -> str:
    """One line of ``message`` without credentials or URL user info."""
    environ = os.environ if environ is None else environ
    line = " ".join(message.split())
    line = _URL.sub(lambda match: bare_url(match[0]), line)
    for name, value in environ.items():
        if len(value) >= 6 and _SECRET_VARIABLE.search(name.upper()):
            line = line.replace(value, "***")
    line = _SECRET_TEXT.sub("***", line)
    return line[:limit]


def with_error(state: RefreshState, message: str) -> RefreshState:
    return replace(state, error=redact(message))


def state_path(collections_path: Path, name: str) -> Path:
    return Path(collections_path) / STATE_DIRECTORY / f"{name}.json"


def read_state(
    collections_path: Path, name: str, created_time: str
) -> RefreshState | None:
    """The stored state; ``None`` when absent, unreadable or of an earlier build."""
    try:
        raw = json.loads(state_path(collections_path, name).read_text("utf-8"))
        state = RefreshState(
            created_time=str(raw["createdTime"]),
            last_attempt_at=str(raw["lastAttemptAt"]),
            consecutive_failures=int(raw["consecutiveFailures"]),
            next_attempt_at=str(raw["nextAttemptAt"]),
            error=str(raw.get("error", "")),
        )
    except OSError, ValueError, KeyError, TypeError:
        return None
    return state if state.created_time == created_time else None


def write_state(collections_path: Path, name: str, state: RefreshState) -> None:
    """Replace the sidecar atomically; the caller holds the collection guard."""
    path = state_path(collections_path, name)
    path.parent.mkdir(exist_ok=True)
    body = json.dumps(
        {
            "createdTime": state.created_time,
            "lastAttemptAt": state.last_attempt_at,
            "consecutiveFailures": state.consecutive_failures,
            "nextAttemptAt": state.next_attempt_at,
            "error": state.error,
        }
    )
    fd, staged = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.replace(staged, path)
    finally:
        Path(staged).unlink(missing_ok=True)


def remove_state(collections_path: Path, name: str) -> None:
    state_path(collections_path, name).unlink(missing_ok=True)


def _lock_path(collections_path: Path, name: str) -> Path:
    return state_path(collections_path, name).with_suffix(".lock")


@contextmanager
def attempting(collections_path: Path, name: str) -> Generator[None, None, None]:
    """Mark an attempt as running for as long as this process lives in the block.

    An OS lock, not a pid, so a killed worker is never taken for a running one.
    """
    if os.name != "posix":  # refresh is off there
        yield
        return
    import fcntl

    path = _lock_path(collections_path, name)
    path.parent.mkdir(exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        # Blocking: only a status read can hold it, and only for a moment.
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def _probing(collections_path: Path, name: str) -> Generator[bool, None, None]:
    """Whether an attempt is running; if not, none can start inside the block."""
    if os.name != "posix":
        yield False
        return
    import fcntl

    try:
        fd = os.open(_lock_path(collections_path, name), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        yield False
        return
    try:
        try:
            # Shared, so that two status reads do not take each other for a worker.
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            running = False
        except BlockingIOError:
            running = True
        yield running
    finally:
        os.close(fd)


def read_stamp(collections_path: Path, name: str) -> CollectionStamp | None:
    """The collection's manifest stamp; ``None`` when there is no readable v2 one."""
    directory = Path(collections_path) / name
    try:
        with reading(directory):
            raw = json.loads((directory / "manifest.json").read_text("utf-8"))
        if raw.get("version") != "2" or not isinstance(raw.get("reader"), dict):
            return None
        return CollectionStamp(
            created_time=str(raw.get("createdTime") or ""),
            updated_time=str(raw.get("updatedTime") or ""),
            reader=raw["reader"],
        )
    except OSError, ValueError, AttributeError:
        return None


def history(collections_path: Path, name: str) -> dict[str, Any] | None:
    """The failure a status surface shows; ``None`` when there is none.

    A running attempt is not a failure, so nothing is shown while one runs.
    """
    stamp = read_stamp(collections_path, name)
    if stamp is None:
        return None
    state = read_state(collections_path, name, stamp.created_time)
    if state is not None and state.error == _UNFINISHED:
        with _probing(collections_path, name) as running:
            # Read again: the worker may have finished since the first read.
            state = (
                None
                if running
                else read_state(collections_path, name, stamp.created_time)
            )
    state = current(state, stamp.updated_time)
    if state is None:
        return None
    return {
        "last_attempt_at": state.last_attempt_at,
        "consecutive_failures": state.consecutive_failures,
        "next_attempt_at": state.next_attempt_at,
        "error": state.error,
    }
