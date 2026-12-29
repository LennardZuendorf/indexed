"""Which manifests an unattended refresh accepts (connectors/_incremental)."""

from __future__ import annotations

import pytest

from indexed.connectors._incremental import incremental_blocker


@pytest.mark.parametrize(
    "reader",
    [
        {"type": "jira"},
        {"type": "jiraCloud"},
        {"type": "confluence", "includeAttachments": False},
        {"type": "confluenceCloud", "includeAttachments": True},
        {"type": "outline"},
        {"type": "notion"},
        {"type": "github", "includePullRequests": False, "project": None},
        {"type": "github", "includePullRequests": True, "project": None},
        {"type": "github", "includePullRequests": False, "project": "acme/3"},
    ],
    ids=lambda r: r["type"],
)
def test_incremental_blocker_allows_incremental_sources(reader) -> None:
    assert incremental_blocker(reader) is None


@pytest.mark.parametrize(
    ("reader", "expected"),
    [
        ({"type": "confluence"}, "rebuild"),
        ({"type": "confluenceCloud"}, "rebuild"),
        ({"type": "localFiles"}, "refreshed by watching (watch_enabled)"),
        ({"type": "other"}, "other sources"),
        ({}, "unknown"),
    ],
)
def test_incremental_blocker_names_the_reason(reader, expected) -> None:
    reason = incremental_blocker(reader)
    assert reason is not None and expected in reason
    assert "\n" not in reason
