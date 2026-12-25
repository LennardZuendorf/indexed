"""Strict reads: the flag, and what the batch reader does with it."""

import asyncio
import traceback

import pytest

from indexed.utils.batch import read_items_in_batches
from indexed.utils.strict_reads import (
    IncompleteReadError,
    strict_reads,
    strict_reads_enabled,
    bare_url,
)

pytestmark = pytest.mark.unit


def _read(read_batch, **kwargs) -> list:
    return list(
        read_items_in_batches(
            read_batch,
            lambda r: r["items"],
            lambda r: r["total"],
            batch_size=2,
            itemsName="issues",
            **kwargs,
        )
    )


def _with_broken_item(start: int, size: int) -> dict:
    """Item 1 can never be read."""
    if start <= 1 < start + size:
        raise ValueError("boom")
    return {"items": [0, 1, 2, 3][start : start + size], "total": 4}


def _short_listing(start: int, size: int) -> dict:
    """The total promises more than the pages hold."""
    return {"items": [0, 1][start : start + size], "total": 4}


def test_flag_is_off_by_default_and_restored() -> None:
    assert not strict_reads_enabled()
    with strict_reads():
        assert strict_reads_enabled()
    assert not strict_reads_enabled()


def test_asyncio_tasks_inherit_the_flag() -> None:
    async def inner() -> bool:
        return strict_reads_enabled()

    async def run() -> bool:
        return await asyncio.create_task(inner())

    with strict_reads():
        assert asyncio.run(run())


def test_off_skips_a_failing_item() -> None:
    assert _read(_with_broken_item) == [0, 2, 3]


def test_strict_raises_on_a_failing_item() -> None:
    with strict_reads(), pytest.raises(IncompleteReadError) as error:
        _read(_with_broken_item, source="Jira query 'project = X'")
    assert "project = X" in str(error.value)
    assert "issues at position 1" in str(error.value)


def test_strict_reads_an_item_that_only_failed_in_a_batch() -> None:
    def read_batch(start: int, size: int) -> dict:
        if size > 1:
            raise ValueError("batch too large")
        return {"items": [0, 1][start : start + size], "total": 2}

    with strict_reads():
        assert _read(read_batch) == [0, 1]


def test_off_stops_quietly_on_an_early_empty_page() -> None:
    assert _read(_short_listing) == [0, 1]


def test_strict_raises_on_an_early_empty_page() -> None:
    with strict_reads(), pytest.raises(IncompleteReadError, match="empty issues page"):
        _read(_short_listing, source="CQL 'space = X'")


def test_explicit_argument_overrides_the_context() -> None:
    with strict_reads():
        assert _read(_short_listing, strict=False) == [0, 1]
    with pytest.raises(IncompleteReadError):
        _read(_short_listing, strict=True)


def test_error_names_the_failure_without_quoting_it() -> None:
    def read_batch(start: int, size: int) -> dict:
        raise ValueError("https://x.test/?sig=SECRET")

    with strict_reads(), pytest.raises(IncompleteReadError) as error:
        _read(read_batch)
    assert "ValueError" in str(error.value)
    assert "SECRET" not in "".join(traceback.format_exception(error.value))


def test_bare_url_never_raises_on_a_malformed_url() -> None:
    """It labels a download warning, so it must not fail with strict reads off."""
    assert bare_url("http://[abc?token=secret") == "<malformed URL>"
