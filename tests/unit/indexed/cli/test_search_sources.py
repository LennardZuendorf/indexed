"""``declare_sources``: what a source declaration carries about its age."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from indexed.cli.search_sources import declare_sources
from indexed.mcp.formatting import build_search_payload

pytestmark = pytest.mark.unit


def _declare(updated_time: Any, *, managed: bool = False) -> dict:
    status = SimpleNamespace(
        name="docs", indexers=["model"], updated_time=updated_time, managed=managed
    )
    return declare_sources(names=["docs"], statuses=[status])[0]


def test_declaration_carries_refreshed_at() -> None:
    stamp = "2026-12-01T10:00:00+00:00"

    assert _declare(stamp)["refreshed_at"] == stamp


@pytest.mark.parametrize("value", ["", None, 17])
def test_declaration_omits_empty_refreshed_at(value: Any) -> None:
    assert "refreshed_at" not in _declare(value)


def test_declaration_omits_unparseable_refreshed_at() -> None:
    assert "refreshed_at" not in _declare("last Tuesday")


@pytest.mark.parametrize("managed", [False, True])
def test_a_searched_source_states_the_age_of_the_index_that_answered(
    managed: bool,
) -> None:
    declared, searched = "2026-12-01T10:00:00+00:00", "2026-12-02T10:00:00+00:00"
    declaration = _declare(declared, managed=managed)

    def source(result: dict) -> dict:
        return build_search_payload({"docs": result}, "q", sources=[declaration])[
            "sources"
        ][0]

    assert source({"results": [], "refreshedAt": searched})["refreshed_at"] == searched
    # No checkout index answered, and the collection's own time belongs to none.
    assert source({"error": "stale"}).get("refreshed_at") == (
        None if managed else declared
    )
