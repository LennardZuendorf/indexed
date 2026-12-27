"""Partial sync records the same pull-request links as a full read."""

from __future__ import annotations

from typing import Any

import pytest

from indexed.connectors.github.connector import GitHubConnector
from indexed.connectors.github.schema import GitHubConfig

from ._fake_github import FakeGitHub

pytestmark = pytest.mark.unit


class _LinkedGitHub(FakeGitHub):
    """Answers the link fields, or times out on them when ``refuse`` is set."""

    refuse = False

    def respond(self, query: str, v: dict[str, Any]) -> dict[str, Any]:
        asked = "closingIssuesReferences" in query
        if asked and self.refuse:
            return {"data": None, "errors": [{"type": "TIMEOUT"}]}
        payload = super().respond(query, v)
        if asked and "query Nodes" in query:
            empty = {"nodes": [], "pageInfo": {"hasNextPage": False}}
            for node in payload["data"]["nodes"]:
                node |= {
                    "merged": True,
                    "mergeCommit": {"oid": "a" * 40},
                    "commits": empty,
                    "files": empty,
                    "closingIssuesReferences": empty,
                }
        return payload


@pytest.mark.parametrize("refuse", [False, True])
def test_fetch_asks_for_links_and_retries_omitted_ones(refuse: bool) -> None:
    with _LinkedGitHub("acme/api").installed() as github:
        github.add("acme/api", 1, pr=True)
        connector = GitHubConnector(
            GitHubConfig(token="t", repos=["acme/api"], include_pull_requests=True)
        )
        listed = connector.sync.listing(frozenset()).items["acme/api#1"]
        github.refuse = refuse

        (item,) = connector.sync.fetch(["acme/api#1"])

    (document,) = connector.converter.convert(item.raw)
    assert item.complete
    truncated = document["links"]["truncated"]
    if refuse:
        assert "mergeCommit" in truncated
        assert item.token not in (None, listed)
    else:
        assert truncated == []
        assert item.token is None
        assert [r["relation"] for r in document["links"]["refs"]] == ["merged_as"]
