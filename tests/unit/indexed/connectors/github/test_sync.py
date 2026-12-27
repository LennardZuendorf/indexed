"""Partial sync over the GraphQL wire: listing, fetch and confirmation."""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any

import pytest

from indexed.connectors.github.connector import GitHubConnector
from indexed.connectors.github.schema import GitHubConfig
from indexed.protocols import SourceSync
from indexed.utils.strict_reads import IncompleteReadError, strict_reads

from ._fake_github import FakeGitHub

pytestmark = pytest.mark.unit


@pytest.fixture
def github() -> Generator[FakeGitHub]:
    with FakeGitHub("acme/api").installed() as fake:
        yield fake


def _connector(**settings: Any) -> GitHubConnector:
    settings.setdefault("repos", ["acme/api"])
    return GitHubConnector(GitHubConfig(token="t", **settings))


def _listing(sync: SourceSync, *known: str):
    with strict_reads():
        return sync.listing(frozenset(known))


def _gone(sync: SourceSync, *ids: str) -> set[str]:
    now = datetime.now(timezone.utc)
    with strict_reads():
        return sync.confirm_gone(list(ids), absent_since=dict.fromkeys(ids, now))


def _fetch(sync: SourceSync, *ids: str) -> dict[str, Any]:
    return {item.doc_id: item for item in sync.fetch(list(ids))}


def test_listing_covers_repo_prs_and_board_across_pages(github: FakeGitHub) -> None:
    for number in (1, 2, 3):
        github.add("acme/api", number)
    github.add("acme/api", 4, pr=True)
    github.pin(github.add("other/lib", 9))
    draft = github.pin(None)

    listing = _listing(_connector(include_pull_requests=True, project="acme/1").sync)

    assert set(listing.items) == {
        "acme/api#1",
        "acme/api#2",
        "acme/api#3",
        "acme/api#4",
        "other/lib#9",
        f"project:{draft}",
    }
    assert listing.containers["acme/api#1"] == "acme/api"
    assert listing.containers["other/lib#9"] == "other/lib"
    assert listing.containers[f"project:{draft}"] == "project:acme/1"
    assert not listing.missing and not listing.unsure
    assert not github.fetched


def test_listing_reports_the_indexed_id_and_never_reformats(
    github: FakeGitHub,
) -> None:
    github.pin(github.add("Acme/API", 1))
    sync = _connector(repos=["ACME/api"], project="acme/1").sync

    assert set(_listing(sync).items) == {"ACME/api#1"}
    assert set(_listing(sync, "acme/Api#1").items) == {"acme/Api#1"}
    # Both forms were indexed by an earlier release: neither is dropped.
    assert set(_listing(sync, "ACME/api#1", "Acme/API#1").items) == {
        "ACME/api#1",
        "Acme/API#1",
    }


@pytest.mark.parametrize("change", ["issue", "comment", "count", "field", "item"])
def test_the_token_moves_with_what_is_rendered(github: FakeGitHub, change: str) -> None:
    node = github.add("acme/api", 1, comments=("a",))
    item = github.pin(node, fields={"Status": "Todo"})
    sync = _connector(project="acme/1").sync
    before = _listing(sync).items["acme/api#1"]
    assert _listing(sync).items["acme/api#1"] == before

    if change == "issue":
        github.items[node]["updatedAt"] = "2026-02-01T00:00:00Z"
    elif change == "comment":
        github.items[node]["comment_updated"] = "2026-02-01T00:00:00Z"
    elif change == "count":
        github.items[node]["comments"] = []
    elif change == "field":
        github.board[item]["fields"]["Status"] = "Done"
    else:
        github.board[item]["updatedAt"] = "2026-02-01T00:00:00Z"

    assert _listing(sync).items["acme/api#1"] != before


def test_listing_needs_an_identity(github: FakeGitHub) -> None:
    github.viewer = None
    with pytest.raises(IncompleteReadError):
        _listing(_connector().sync)


def test_a_vanished_repository_is_missing(github: FakeGitHub) -> None:
    github.add("acme/api", 1)
    listing = _listing(_connector(repos=["acme/api", "Acme/Gone"]).sync)
    assert listing.missing == {"acme/gone"}
    assert set(listing.items) == {"acme/api#1"}


def test_redacted_board_content_is_unsure(github: FakeGitHub) -> None:
    github.pin(github.add("acme/api", 1))
    item = github.pin(None)
    github.board[item]["redacted"] = True
    sync = _connector(project="acme/1").sync

    listing = _listing(sync, f"project:{item}", "secret/repo#3", "acme/api#7")

    assert listing.unsure == {f"project:{item}", "secret/repo#3"}
    assert _gone(sync, "secret/repo#3", f"project:{item}") == set()


def test_fetch_reads_only_the_requested_items(github: FakeGitHub) -> None:
    first = github.add("acme/api", 1, comments=("hello",))
    github.add("acme/api", 2)
    item = github.pin(first, fields={"Status": "Todo"})
    draft = github.pin(None)
    sync = _connector(project="acme/1").sync
    _listing(sync)

    fetched = _fetch(sync, "acme/api#1", f"project:{draft}")

    assert github.fetched == [first, draft]
    assert item != draft
    issue = fetched["acme/api#1"]
    assert issue.complete
    assert issue.raw["project_fields"] == {"Status": "Todo"}
    assert [c["body"] for c in issue.raw["comments"]] == ["hello"]
    assert fetched[f"project:{draft}"].raw["kind"] == "draft"


def test_an_item_gone_since_the_listing_is_not_yielded(github: FakeGitHub) -> None:
    node = github.add("acme/api", 1)
    github.add("acme/api", 2)
    sync = _connector().sync
    _listing(sync)
    github.delete(node)

    with strict_reads():
        assert set(_fetch(sync, "acme/api#1", "acme/api#2")) == {"acme/api#2"}


def test_an_unreadable_item_fails_strict_and_is_skipped_otherwise(
    github: FakeGitHub,
) -> None:
    node = github.add("acme/api", 1)
    sync = _connector().sync
    _listing(sync)
    github.forbidden.add(node)

    assert _fetch(sync, "acme/api#1") == {}
    with strict_reads(), pytest.raises(IncompleteReadError):
        _fetch(sync, "acme/api#1")


def test_a_lost_comment_page_is_incomplete(github: FakeGitHub) -> None:
    node = github.add("acme/api", 1, comments=("hello",))
    github.broken_comments.add(node)
    sync = _connector().sync
    _listing(sync)

    assert not _fetch(sync, "acme/api#1")["acme/api#1"].complete


def test_deleted_transferred_and_filtered_out_items_are_gone(
    github: FakeGitHub,
) -> None:
    github.add("acme/api", 2, state="CLOSED")
    github.add("acme/api", 3, labels=("other",))
    github.add("acme/api", 4, pr=True, labels=("bug",))
    github.add("acme/api", 5, labels=("Bug",))
    sync = _connector(state="open", labels=["bug"]).sync
    _listing(sync)

    assert _gone(sync, "acme/api#1", "acme/api#2", "acme/api#3", "acme/api#4") == {
        "acme/api#1",
        "acme/api#2",
        "acme/api#3",
        "acme/api#4",
    }
    # The listing skipped an item that still matches: not gone.
    assert _gone(sync, "acme/api#5") == set()


def test_board_membership_keeps_a_filtered_out_item(github: FakeGitHub) -> None:
    node = github.add("acme/api", 1, state="CLOSED")
    item = github.pin(node)
    sync = _connector(state="open", project="acme/1").sync

    assert set(_listing(sync, "acme/api#1").items) == {"acme/api#1"}
    assert _gone(sync, "acme/api#1") == set()
    github.board[item]["archived"] = True
    _listing(sync)
    assert _gone(sync, "acme/api#1") == {"acme/api#1"}


def test_removed_from_the_board_is_gone(github: FakeGitHub) -> None:
    node = github.add("other/lib", 9)
    draft = github.pin(None)
    sync = _connector(project="acme/1").sync
    _listing(sync)

    assert _gone(sync, "other/lib#9", f"project:{draft}", "project:PVTI_404") == {
        "other/lib#9",
        "project:PVTI_404",
    }
    github.pin(node)
    _listing(sync)
    assert _gone(sync, "other/lib#9") == set()


def test_an_unreadable_foreign_repository_proves_nothing(
    github: FakeGitHub,
) -> None:
    sync = _connector(project="acme/1").sync
    _listing(sync)
    assert _gone(sync, "secret/repo#3") == set()


def test_a_missing_configured_repository_confirms_its_items(
    github: FakeGitHub,
) -> None:
    sync = _connector(repos=["acme/gone"]).sync
    assert _listing(sync).missing == {"acme/gone"}
    assert _gone(sync, "acme/gone#1") == {"acme/gone#1"}


def test_a_repository_vanishing_after_the_listing_raises(github: FakeGitHub) -> None:
    sync = _connector().sync
    _listing(sync)
    del github.repos["acme/api"]
    with pytest.raises(IncompleteReadError):
        _gone(sync, "acme/api#1")


def test_a_renamed_repository_drops_the_old_id_of_a_listed_item(
    github: FakeGitHub,
) -> None:
    node = github.add("other/new", 9)
    github.pin(node)
    github.renamed["other/old"] = "other/new"
    sync = _connector(project="acme/1").sync
    assert set(_listing(sync, "other/old#9").items) == {"other/new#9"}
    assert _gone(sync, "other/old#9") == {"other/old#9"}


def test_container_of_needs_no_request(github: FakeGitHub) -> None:
    sync = _connector(project="acme/1").sync
    assert sync.container_of("Acme/API#1", "") == "acme/api"
    assert sync.container_of("project:PVTI_1", "") == "project:acme/1"
    assert sync.container_of("nonsense", "") is None
    assert not github.operations


def test_a_transferred_item_is_gone(github: FakeGitHub) -> None:
    node = github.add("other/lib", 30)
    github.moved[("acme/api", 1)] = node
    sync = _connector().sync
    _listing(sync)
    assert _gone(sync, "acme/api#1") == {"acme/api#1"}


def test_pull_requests_off_keeps_only_those_on_the_board(github: FakeGitHub) -> None:
    node = github.add("acme/api", 1, pr=True)
    item = github.pin(node)
    sync = _connector(project="acme/1").sync

    assert set(_listing(sync).items) == {"acme/api#1"}
    assert _fetch(sync, "acme/api#1")["acme/api#1"].raw["kind"] == "pull_request"
    del github.board[item]
    _listing(sync)
    assert _gone(sync, "acme/api#1") == {"acme/api#1"}


def test_a_converted_draft_replaces_the_draft_document(github: FakeGitHub) -> None:
    item = github.pin(None)
    sync = _connector(project="acme/1").sync
    _listing(sync)
    github.board[item]["content"] = github.add("acme/api", 1)

    assert set(_listing(sync, f"project:{item}").items) == {"acme/api#1"}
    assert _gone(sync, f"project:{item}") == {f"project:{item}"}


def test_an_unreadable_foreign_repository_is_unsure_without_redaction(
    github: FakeGitHub,
) -> None:
    github.add("other/lib", 1)
    github.locked.add("other/lib")
    sync = _connector(project="acme/1").sync

    listing = _listing(sync, "secret/repo#3", "other/lib#1", "acme/api#7")

    assert listing.unsure == {"secret/repo#3", "other/lib#1"}


def test_a_forbidden_foreign_item_is_left_out_of_the_confirmation(
    github: FakeGitHub,
) -> None:
    github.add("other/lib", 1)
    sync = _connector(project="acme/1").sync
    _listing(sync)
    github.locked.add("other/lib")

    assert _gone(sync, "other/lib#1", "acme/api#7") == {"acme/api#7"}


@pytest.mark.parametrize("memberships", [None, {"nodes": [None], "pageInfo": {}}])
def test_unknown_memberships_prove_nothing(
    github: FakeGitHub, memberships: Any
) -> None:
    github.add("acme/api", 1, state="CLOSED")
    github.add("other/lib", 2)
    sync = _connector(state="open", project="acme/1").sync
    _listing(sync)
    github.project_items = memberships
    if memberships:
        memberships["pageInfo"]["hasNextPage"] = False

    assert _gone(sync, "acme/api#1", "other/lib#2") == set()


@pytest.mark.parametrize("redacted", [False, True])
def test_not_found_beside_redacted_items(github: FakeGitHub, redacted: bool) -> None:
    github.add("other/lib", 1)
    hidden_pr = github.add("acme/api", 8, pr=True)
    github.forbidden.add(hidden_pr)  # the token cannot read pull requests
    item = github.pin(None)
    github.board[item]["redacted"] = redacted
    sync = _connector(project="acme/1").sync
    _listing(sync)

    gone = _gone(sync, "other/lib#99", "acme/api#8")

    assert gone == (set() if redacted else {"other/lib#99", "acme/api#8"})


@pytest.mark.parametrize("pull_requests", [False, True])
def test_a_deleted_issue_beside_redacted_items(
    github: FakeGitHub, pull_requests: bool
) -> None:
    github.add("acme/api", 2, pr=True)  # proof that pull requests are readable
    item = github.pin(None)
    github.board[item]["redacted"] = True
    sync = _connector(project="acme/1", include_pull_requests=pull_requests).sync
    _listing(sync)

    assert _gone(sync, "acme/api#1") == {"acme/api#1"}


def test_an_empty_label_list_filters_nothing(github: FakeGitHub) -> None:
    github.add("acme/api", 1)
    sync = _connector(labels=[]).sync

    assert set(_listing(sync).items) == {"acme/api#1"}
    assert _gone(sync, "acme/api#1") == set()
