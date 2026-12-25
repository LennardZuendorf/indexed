"""When a collection is due, how a failure backs off, and the sidecar file."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from indexed.core import refresh_state as rs
from indexed.utils.duration import parse_interval

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
HOUR = 3600.0


def _ago(**delta: float) -> str:
    return (NOW - timedelta(**delta)).isoformat()


def _failed(failures: int = 1, *, ago_minutes: float = 1) -> rs.RefreshState:
    state = None
    for _ in range(failures):
        state = rs.record_attempt(
            state, "c1", HOUR, NOW - timedelta(minutes=ago_minutes)
        )
    assert state is not None
    return state


@pytest.mark.parametrize(
    ("updated", "due"),
    [
        (_ago(minutes=59), False),
        (_ago(minutes=60), True),
        (_ago(days=3), True),
        (None, True),
        ("yesterday", True),
    ],
)
def test_due_after_the_interval(updated: str | None, due: bool) -> None:
    assert rs.is_due(NOW, updated, HOUR, None) is due


def test_a_time_without_zone_counts_as_utc() -> None:
    assert not rs.is_due(NOW, "2026-01-01T11:30:00", HOUR, None)


@pytest.mark.parametrize(
    ("failures", "delay"),
    [(0, 3600.0), (1, 7200.0), (3, 28800.0), (20, 86400.0), (5000, 86400.0)],
)
def test_delay_doubles_up_to_a_day(failures: int, delay: float) -> None:
    assert rs.next_delay(HOUR, failures) == delay


def test_a_failure_holds_the_next_attempt_back() -> None:
    state = _failed(ago_minutes=0)

    assert state.consecutive_failures == 1
    assert not rs.is_due(NOW + timedelta(hours=1), _ago(days=1), HOUR, state)
    assert rs.is_due(NOW + timedelta(hours=2), _ago(days=1), HOUR, state)


def test_failures_accumulate() -> None:
    assert _failed(3).consecutive_failures == 3


def test_a_newer_success_clears_the_failure() -> None:
    state = _failed(4, ago_minutes=120)

    assert rs.current(state, _ago(minutes=61)) is None
    assert rs.current(state, _ago(days=1)) is state
    assert rs.is_due(NOW, _ago(minutes=61), HOUR, state)


def test_sidecar_round_trip_lies_outside_the_collection(tmp_path: Path) -> None:
    state = rs.with_error(_failed(), "boom")

    rs.write_state(tmp_path, "docs", state)

    path = rs.state_path(tmp_path, "docs")
    assert path == tmp_path / ".indexed-refresh" / "docs.json"
    assert json.loads(path.read_text()).keys() == {
        "createdTime",
        "lastAttemptAt",
        "consecutiveFailures",
        "nextAttemptAt",
        "error",
    }
    assert rs.read_state(tmp_path, "docs", "c1") == state
    rs.remove_state(tmp_path, "docs")
    rs.remove_state(tmp_path, "docs")
    assert rs.read_state(tmp_path, "docs", "c1") is None


def test_a_rebuilt_collection_ignores_the_old_state(tmp_path: Path) -> None:
    rs.write_state(tmp_path, "docs", _failed())

    assert rs.read_state(tmp_path, "docs", "c2") is None


@pytest.mark.parametrize("content", ["{", "[]", '{"createdTime": "c1"}', ""])
def test_an_unreadable_sidecar_is_ignored(tmp_path: Path, content: str) -> None:
    path = rs.state_path(tmp_path, "docs")
    path.parent.mkdir()
    path.write_text(content)

    assert rs.read_state(tmp_path, "docs", "c1") is None


def test_error_is_one_redacted_line() -> None:
    message = (
        "401 Client Error for url: https://bot:pw@host.example/rest?token=abc#x\n"
        "Authorization: Bearer abcdef123456\n"
        "key s3cr3t-value and ghp_0123456789abcdefghij"
    )

    line = rs.redact(message, {"GITHUB_TOKEN": "s3cr3t-value", "PATH": "/usr/bin"})

    assert "\n" not in line
    for secret in ("bot:pw", "token=abc", "abcdef123456", "s3cr3t", "ghp_0123"):
        assert secret not in line
    assert "401 Client Error" in line
    assert "https://host.example/rest" in line
    assert len(rs.redact("x" * 2000, {})) <= 300


def _collection(base: Path, **manifest: object) -> None:
    (base / "docs").mkdir(parents=True)
    (base / "docs" / "manifest.json").write_text(json.dumps(manifest))


def test_stamp_reads_the_manifest(tmp_path: Path) -> None:
    _collection(
        tmp_path,
        version="2",
        createdTime="c1",
        updatedTime="u1",
        reader={"type": "jira", "query": "q"},
    )

    stamp = rs.read_stamp(tmp_path, "docs")

    assert stamp is not None
    assert (stamp.created_time, stamp.updated_time) == ("c1", "u1")
    assert stamp.source_type == "jira"
    assert rs.read_stamp(tmp_path, "other") is None


def test_report_shows_only_a_current_failure(tmp_path: Path) -> None:
    _collection(
        tmp_path, version="2", createdTime="c1", updatedTime=_ago(days=1), reader={}
    )
    assert rs.history(tmp_path, "docs") is None

    state = rs.with_error(_failed(2), "401 from the API")
    rs.write_state(tmp_path, "docs", state)

    assert rs.history(tmp_path, "docs") == {
        "last_attempt_at": state.last_attempt_at,
        "consecutive_failures": 2,
        "next_attempt_at": state.next_attempt_at,
        "error": "401 from the API",
    }


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("5m", 300), ("90m", 5400), ("6h", 21600), ("1d", 86400), (" 1H ", 3600)],
)
def test_interval_text(text: str, seconds: float) -> None:
    assert parse_interval(text) == seconds


@pytest.mark.parametrize("text", ["4m", "299s", "0h", "", "1.5h", "-1h", "1w", "h"])
def test_interval_refused(text: str) -> None:
    with pytest.raises(ValueError):
        parse_interval(text)
