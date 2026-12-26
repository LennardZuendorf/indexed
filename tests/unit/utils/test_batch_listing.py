"""Listings follow the cursor or the pages; a reported total never ends one."""

from __future__ import annotations

import pytest

from indexed.utils.batch import read_items_in_batches
from indexed.utils.strict_reads import IncompleteReadError, strict_reads

PAGES: dict[str | None, tuple[list[int], str | None]] = {
    None: ([1, 2], "b"),
    "b": ([], "c"),
    "c": ([3], None),
}


def _read(total, pages=PAGES, **kwargs):
    def read_batch(start, size, cursor=None):
        items, following = pages[cursor]
        return {"items": items, "next": following, "total": total}

    return list(
        read_items_in_batches(
            read_batch,
            lambda r: r["items"],
            lambda r: r["total"],
            batch_size=2,
            cursor_parser=lambda r: r["next"],
            **kwargs,
        )
    )


@pytest.mark.parametrize("total", [None, 0, 1, 99])
def test_cursor_pages_are_followed_to_the_end(total) -> None:
    with strict_reads():
        assert _read(total) == [1, 2, 3]


def test_repeated_cursor_fails_when_strict() -> None:
    pages = {None: ([1], "b"), "b": ([2], "b")}
    with pytest.raises(IncompleteReadError, match="same cursor"):
        _read(None, pages, strict=True)
    assert _read(None, pages, strict=False) == [1, 2]


def test_offset_pages_without_a_total_end_on_an_empty_page() -> None:
    offsets: list[int] = []

    def read_batch(start, size):
        offsets.append(start)
        return list(range(5))[start : start + 2]  # server pages of 2

    with strict_reads():
        items = list(
            read_items_in_batches(
                read_batch, lambda r: r, lambda r: None, batch_size=10
            )
        )
    assert items == [0, 1, 2, 3, 4]
    assert offsets == [0, 2, 4, 5]


def test_a_server_ignoring_the_offset_does_not_loop_without_a_total() -> None:
    calls: list[int] = []

    def read_batch(start, size):
        calls.append(start)
        assert len(calls) < 10, "looping"
        return [1, 2]

    args = (read_batch, lambda r: r, lambda r: None)
    with pytest.raises(IncompleteReadError, match="same page"):
        list(read_items_in_batches(*args, batch_size=2, strict=True))
    calls.clear()
    assert list(read_items_in_batches(*args, batch_size=2, strict=False)) == [1, 2]
