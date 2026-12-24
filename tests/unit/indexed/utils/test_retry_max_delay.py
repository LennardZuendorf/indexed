"""``execute_with_retry(max_delay=...)``: never wait longer than the caller allows."""

from types import SimpleNamespace

import pytest

from indexed.utils import retry


class _Limited(Exception):
    status_code = 429

    def __init__(self, retry_after: str) -> None:
        super().__init__("limited")
        self.response = SimpleNamespace(headers={"Retry-After": retry_after})


def _run(monkeypatch, retry_after: str, **kwargs) -> tuple[list[float], int]:
    waited: list[float] = []
    calls: list[None] = []
    monkeypatch.setattr(retry.time, "sleep", waited.append)

    def limited() -> None:
        calls.append(None)
        raise _Limited(retry_after)

    with pytest.raises(_Limited):
        retry.execute_with_retry(limited, "get", **kwargs)
    return waited, len(calls)


def test_retry_after_beyond_max_delay_gives_up_at_once(monkeypatch):
    assert _run(monkeypatch, "86400", max_delay=30) == ([], 1)


def test_retry_after_within_max_delay_is_honoured(monkeypatch):
    assert _run(monkeypatch, "30", max_delay=30) == ([30.0, 30.0], 3)


def test_backoff_is_capped_at_max_delay(monkeypatch):
    assert _run(monkeypatch, "0", delay=20, max_delay=30) == ([20, 30], 3)


def test_retry_after_is_unbounded_by_default(monkeypatch):
    assert _run(monkeypatch, "86400") == ([86400.0, 86400.0], 3)
