"""Partial sync of Confluence Server and Cloud against an in-memory wire."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest

from indexed.connectors.confluence._pagination import follow_next, resolve_link
from indexed.connectors.confluence.connector import (
    ConfluenceCloudConnector,
    ConfluenceConnector,
)
from indexed.core.errors import UnsafeDeletionError
from indexed.core.v2.sync import SyncState, read_changes
from indexed.protocols import MIN_ABSENCE
from indexed.utils.strict_reads import IncompleteReadError, strict_reads

from ._fake_confluence import Attachment, Comment, FakeConfluence, Page

pytestmark = pytest.mark.connectors


def _page(n: int, **fields: Any) -> Page:
    return Page(str(n), title=f"Page {n}", **fields)


def _connector(wire: FakeConfluence, **kwargs: Any) -> Any:
    if wire.cloud:
        return ConfluenceCloudConnector(
            wire.base_url, "space = ENG", "a@example.com", "tok", **kwargs
        )
    return ConfluenceConnector(wire.base_url, "space = ENG", token="tok", **kwargs)


@pytest.fixture(params=[False, True], ids=["server", "cloud"])
def wire(request: pytest.FixtureRequest) -> Iterator[FakeConfluence]:
    fake = FakeConfluence(cloud=request.param, pages=[_page(n) for n in range(1, 6)])
    with patch("requests.get", fake.get):
        yield fake


class _Ids:
    def convert(self, raw: dict) -> list[dict]:
        page = raw["page"].get("content", raw["page"])
        return [{"id": page["id"], "raw": raw}]


def _sync(connector: Any, state: SyncState | None = None, **kwargs: Any) -> Any:
    state = state or SyncState()
    indexed = dict.fromkeys(state.tokens, "")
    return read_changes("c", connector.sync, _Ids(), state, indexed, **kwargs)


def _raw(connector: Any, doc_id: str) -> dict:
    (item,) = connector.sync.fetch([doc_id])
    return item.raw


def _token(connector: Any, doc_id: str) -> str:
    return connector.sync.listing(frozenset()).items[doc_id]


# --- listing -----------------------------------------------------------------


def test_listing_follows_next_links_past_a_capped_total(wire: FakeConfluence) -> None:
    listing = _connector(wire).sync.listing(frozenset())

    assert sorted(listing.items) == ["1", "2", "3", "4", "5"]
    assert set(listing.containers.values()) == {"ENG"}
    assert not listing.unsure and not listing.missing


@pytest.mark.parametrize("user_type", ["anonymous", None])
def test_an_anonymous_user_lists_and_deletes_nothing(
    wire: FakeConfluence, user_type: str | None
) -> None:
    connector = _connector(wire)
    state = _sync(connector).state
    wire.user_type = user_type  # type: ignore[assignment]
    wire.pages.clear()

    with pytest.raises(Exception, match="anonymous"):
        _sync(connector, state, allow_deletions=True)
    with pytest.raises(Exception, match="anonymous"):
        connector.sync.confirm_gone(["1"], absent_since={"1": datetime.now(UTC)})


def test_an_unreadable_listing_page_fails(wire: FakeConfluence) -> None:
    wire.failures["/content/search"] = 403

    with pytest.raises(Exception, match="403"):
        _connector(wire).sync.listing(frozenset())


def _changes() -> dict[str, Any]:
    def edit_page(page: Page) -> None:
        page.version += 1

    def rename_parent(page: Page) -> None:
        page.ancestors[0] = (page.ancestors[0][0], "Renamed")

    def add_comment(page: Page) -> None:
        page.comments.append(Comment("c9"))

    def edit_comment(page: Page) -> None:
        page.comments[-1].version += 1

    def remove_comment(page: Page) -> None:
        page.comments.pop()

    def add_nested_reply(page: Page) -> None:
        page.comments[0].replies[0].replies.append(Comment("r9"))

    def edit_reply(page: Page) -> None:
        page.comments[0].replies[0].version += 1

    def add_attachment(page: Page) -> None:
        page.attachments.append(Attachment("a9"))

    def edit_attachment(page: Page) -> None:
        page.attachments[-1].version += 1

    def remove_attachment(page: Page) -> None:
        page.attachments.pop()

    return {f.__name__: f for f in locals().values()}


@pytest.mark.parametrize("name", _changes())
def test_every_rendered_change_moves_the_token(wire: FakeConfluence, name: str) -> None:
    page = wire.pages["1"]
    page.ancestors = [("100", "Parent")]
    page.comments = [
        Comment("c1", replies=[Comment("r1")]),
        Comment("c2"),
        Comment("c3"),
        Comment("c4"),
    ]
    page.attachments = [Attachment("a1"), Attachment("a2"), Attachment("a3")]
    connector = _connector(wire, include_attachments=True)
    before = _token(connector, "1")
    assert _token(connector, "1") == before

    _changes()[name](page)

    assert _token(connector, "1") != before


def test_nested_replies_and_every_batch_are_fetched(wire: FakeConfluence) -> None:
    deep = Comment("r2", body="deepest")
    wire.pages["1"].comments = [
        Comment("c1", replies=[Comment("r1", replies=[deep])]),
        *[Comment(f"c{n}") for n in range(2, 8)],
    ]
    wire.pages["1"].attachments = [Attachment(f"a{n}") for n in range(5)]

    raw = _raw(_connector(wire, include_attachments=True), "1")

    bodies = [c["body"]["storage"]["value"] for c in raw["comments"]]
    assert len(bodies) == 9 and "<p>deepest</p>" in bodies
    assert len(raw["attachments"]) == 5
    assert raw["attachments"][0]["bytes"] == b"attached"


def test_top_level_comments_only(wire: FakeConfluence) -> None:
    wire.pages["1"].comments = [Comment("c1", replies=[Comment("r1")])]
    connector = _connector(wire, read_all_comments=False)
    before = _token(connector, "1")

    wire.pages["1"].comments[0].replies[0].version += 1

    assert _token(connector, "1") == before
    assert [c["id"] for c in _raw(connector, "1")["comments"]] == ["c1"]


def test_the_converted_document_keeps_its_id_url_and_path(
    wire: FakeConfluence,
) -> None:
    wire.pages["1"].ancestors = [("100", "Parent")]
    wire.pages["1"].comments = [Comment("c1", body="remark")]
    connector = _connector(wire)

    (document,) = connector.converter.convert(_raw(connector, "1"))

    root = f"{wire.base_url}/wiki" if wire.cloud else wire.base_url
    assert document["id"] == "1"
    assert document["url"] == f"{root}/spaces/ENG/pages/1"
    assert document["text"].startswith("Parent -> Page 1")
    assert "remark" in document["text"]
    assert connector.sync.container_of("1", document["url"]) == "ENG"


@pytest.mark.parametrize(
    "url, key",
    [
        ("https://w.example.com/display/OPS/Title", "OPS"),
        ("https://w.example.com/spaces/%7Ekim/pages/1", "~kim"),
        ("https://w.example.com/pages/viewpage.action?spaceKey=HB&title=x", "HB"),
        ("https://w.example.com/pages/viewpage.action?pageId=1", None),
        ("", None),
    ],
)
def test_container_of_reads_the_space_from_the_url(url: str, key: str | None) -> None:
    connector = ConfluenceConnector("https://w.example.com", "", token="tok")

    assert connector.sync.container_of("1", url) == key


# --- fetch --------------------------------------------------------------------


def test_fetch_reads_more_than_one_batch_and_skips_the_gone(
    wire: FakeConfluence,
) -> None:
    wire.pages = {str(n): _page(n) for n in range(1, 61)}
    connector = _connector(wire)
    wire.pages["7"].status = "trashed"

    items = list(connector.sync.fetch([str(n) for n in range(1, 61)]))

    assert {i.doc_id for i in items} == set(wire.pages) - {"7"}
    assert all(i.complete for i in items)


@pytest.mark.parametrize("part", ["comment", "attachment"])
def test_a_dropped_child_list_is_incomplete_or_raises_under_strict(
    wire: FakeConfluence, part: str
) -> None:
    connector = _connector(wire, include_attachments=True)
    suffix = "attachments"
    wire.pages["1"].comments = [Comment("c1")]
    wire.pages["1"].attachments = [Attachment("a1")]
    if wire.cloud:
        if part == "comment":
            wire.hidden_comments = {"1"}
        else:
            wire.failures[f"/{suffix}"] = 403
    else:
        wire.failures[f"/child/{part}"] = 403

    (item,) = connector.sync.fetch(["1"])
    assert not item.complete

    with strict_reads(), pytest.raises(IncompleteReadError, match="page 1"):
        list(connector.sync.fetch(["1"]))


@pytest.mark.parametrize("status, complete", [(503, False), (403, True)])
def test_only_a_transient_attachment_failure_is_incomplete(
    wire: FakeConfluence, status: int, complete: bool
) -> None:
    wire.pages["1"].attachments = [Attachment("a1")]
    wire.failures["/a1/download" if wire.cloud else "/download/a1"] = status
    connector = _connector(wire, include_attachments=True)

    (item,) = connector.sync.fetch(["1"])

    assert item.complete is complete
    assert item.raw["attachments"] == []
    if not complete:
        with strict_reads(), pytest.raises(IncompleteReadError):
            list(connector.sync.fetch(["1"]))


def test_an_oversized_attachment_is_skipped_and_complete(wire: FakeConfluence) -> None:
    wire.pages["1"].attachments = [Attachment("a1", size=50_000_000)]

    (item,) = _connector(wire, include_attachments=True).sync.fetch(["1"])

    assert item.complete and item.raw["attachments"] == []


def test_an_unreadable_page_batch(wire: FakeConfluence) -> None:
    connector = _connector(wire)
    wire.failures["/content/search"] = 403

    assert list(connector.sync.fetch(["1", "2"])) == []
    with strict_reads(), pytest.raises(IncompleteReadError):
        list(connector.sync.fetch(["1", "2"]))


# --- deletions -----------------------------------------------------------------


def test_a_trashed_page_is_deleted_at_once(wire: FakeConfluence) -> None:
    connector = _connector(wire)
    state = _sync(connector).state
    wire.pages["2"].status = "trashed"

    result = _sync(connector, state)

    assert result.deletions == ["2"]
    assert result.documents == []


@pytest.mark.parametrize("status", [404, 403])
def test_a_bare_404_or_403_needs_two_absences(
    wire: FakeConfluence, status: int
) -> None:
    connector = _connector(wire)
    state = _sync(connector).state
    del wire.pages["2"]
    if status == 403:
        wire.failures["/2"] = 403

    assert _absent_twice(connector, state) == ["2"]


def _absent_twice(connector: Any, state: SyncState) -> list[str]:
    first = _sync(connector, state)
    assert first.deletions == []
    assert _sync(connector, first.state).deletions == []
    first.state.absent_since = {
        i: t - MIN_ABSENCE - timedelta(seconds=1)
        for i, t in first.state.absent_since.items()
    }
    return _sync(connector, first.state).deletions


def test_a_page_moved_out_of_the_query_needs_two_absences(
    wire: FakeConfluence,
) -> None:
    connector = _connector(wire)
    state = _sync(connector).state
    wire.out_of_query = {"2"}

    assert _absent_twice(connector, state) == ["2"]


def test_a_page_listed_again_forgets_its_absence(wire: FakeConfluence) -> None:
    connector = _connector(wire)
    state = _sync(connector).state
    wire.out_of_query = {"2"}
    absent = _sync(connector, state).state
    wire.out_of_query = set()

    assert "2" not in _sync(connector, absent).state.absent_since


@pytest.mark.parametrize("how", ["unindexed", "unlisted"])
def test_a_stale_or_short_search_index_alone_deletes_nothing(
    wire: FakeConfluence, how: str
) -> None:
    connector = _connector(wire)
    state = _sync(connector).state
    setattr(wire, how, {"2"})

    assert _absent_twice(connector, state) == []


def test_search_warnings_make_the_confirmation_inconclusive(
    wire: FakeConfluence,
) -> None:
    connector = _connector(wire)
    state = _sync(connector).state
    wire.out_of_query = {"2"}
    wire.warnings = ["results may be incomplete"]

    assert _absent_twice(connector, state) == []


def test_an_archived_page_is_deleted_on_the_second_absence(
    wire: FakeConfluence,
) -> None:
    if not wire.cloud:
        pytest.skip("v1 answers 404 for an archived page")
    connector = _connector(wire)
    state = _sync(connector).state
    wire.pages["2"].status = "archived"

    assert _absent_twice(connector, state) == ["2"]


def test_the_control_query_drops_the_sort_clause(wire: FakeConfluence) -> None:
    connector = _connector(wire)
    connector.reader.query = "type=page and space = ENG ORDER BY created desc, title"
    ages = {"2": datetime.now(UTC) - 2 * MIN_ABSENCE}

    assert connector.sync.confirm_gone(["2"], absent_since=ages) == set()
    assert wire.searches[-3:] == [
        "id in (2)",
        "id in (2) and (type=page and space = ENG)",
        "id in (2)",
    ]


def test_a_blog_post_is_not_mistaken_for_a_deleted_page(wire: FakeConfluence) -> None:
    wire.pages["9"] = _page(9, type="blogpost", comments=[Comment("c1")])
    connector = _connector(wire)
    (item,) = connector.sync.fetch(["9"])
    assert item.complete and item.raw["comments"]

    now = datetime.now(UTC)
    assert connector.sync.confirm_gone(["9"], absent_since={"9": now}) == set()


@pytest.mark.parametrize("status", [401, 500])
def test_a_failing_confirmation_deletes_nothing(
    wire: FakeConfluence, status: int
) -> None:
    connector = _connector(wire)
    del wire.pages["2"]
    wire.failures["/2"] = status
    ages = {"2": datetime.now(UTC) - 2 * MIN_ABSENCE}

    with patch("time.sleep"), pytest.raises(Exception, match=str(status)):
        connector.sync.confirm_gone(["2"], absent_since=ages)


def test_an_identity_lost_during_confirmation_deletes_nothing(
    wire: FakeConfluence,
) -> None:
    connector = _connector(wire)
    del wire.pages["2"]
    answers = iter(["known", "anonymous"])
    original = wire._route

    def route(path: str, query: dict) -> tuple[int, Any]:
        if path.endswith("/user/current"):
            return 200, {"type": next(answers)}
        return original(path, query)

    wire._route = route  # type: ignore[method-assign]

    with pytest.raises(Exception, match="anonymous"):
        connector.sync.confirm_gone(["2"], absent_since={"2": datetime.now(UTC)})


def test_a_source_that_lists_nothing_is_refused(wire: FakeConfluence) -> None:
    connector = _connector(wire)
    state = _sync(connector).state
    wire.pages.clear()

    with pytest.raises(UnsafeDeletionError):
        _sync(connector, state)


def test_an_unchanged_source_fetches_nothing(wire: FakeConfluence) -> None:
    connector = _connector(wire)
    state = _sync(connector).state

    result = _sync(connector, state)

    assert result.documents == [] and result.deletions == []


# --- review: live Cloud behaviours ------------------------------------------


def test_childless_pages_need_no_further_request(wire: FakeConfluence) -> None:
    _connector(wire, include_attachments=True).sync.listing(frozenset())

    assert set(wire.requests) == {"/rest/api/user/current", "/rest/api/content/search"}
    if wire.cloud:
        assert not [c for c in wire.searches if c.startswith("type=comment")]


def test_comments_are_read_without_the_childtypes_expansion(
    wire: FakeConfluence,
) -> None:
    wire.child_types = False
    wire.pages["1"].comments = [Comment("c1", body="kept")]

    raw = _raw(_connector(wire), "1")

    assert [c["id"] for c in raw["comments"]] == ["c1"]


def test_comments_search_cannot_find_are_never_an_empty_page() -> None:
    wire = FakeConfluence(cloud=True, pages=[_page(1, comments=[Comment("c1")])])
    wire.hidden_comments = {"1"}

    with patch("requests.get", wire.get):
        connector = _connector(wire)
        result = _sync(connector)
        (item,) = connector.sync.fetch(["1"])

    assert not item.complete
    assert "1" not in result.state.tokens


def test_cloud_reads_no_v2_comment_endpoint() -> None:
    comments = [Comment("c1"), Comment("c2", replies=[Comment("r1")])]
    wire = FakeConfluence(cloud=True, pages=[_page(1, comments=comments)])

    with patch("requests.get", wire.get):
        raw = _raw(_connector(wire), "1")

    assert [c["id"] for c in raw["comments"]] == ["c1", "c2", "r1"]
    assert not [p for p in wire.requests if "-comments" in p]


def test_an_attachment_404_does_not_make_the_page_missing() -> None:
    wire = FakeConfluence(cloud=True, pages=[_page(1, attachments=[Attachment("a1")])])
    wire.failures["/attachments"] = 404

    with patch("requests.get", wire.get):
        connector = _connector(wire, include_attachments=True)
        (item,) = connector.sync.fetch(["1"])
        with pytest.raises(IncompleteReadError, match="page 1"):
            connector.sync.listing(frozenset())

    assert not item.complete


@pytest.mark.parametrize("part", ["comments", "attachments"])
def test_a_page_deleted_while_being_listed_is_omitted(
    wire: FakeConfluence, part: str
) -> None:
    if part == "comments":
        wire.pages["1"].comments = [Comment("c1"), Comment("c2"), Comment("c3")]
    else:
        wire.pages["1"].attachments = [Attachment(f"a{n}") for n in range(3)]
    wire.gone_after_listing = {"1"}

    listing = _connector(wire, include_attachments=True).sync.listing(frozenset())

    assert "1" not in listing.items and "2" in listing.items


def test_a_reindex_between_the_control_searches_deletes_nothing(
    wire: FakeConfluence,
) -> None:
    connector = _connector(wire)
    wire.reindex_after = "id in (2)"
    ages = {"2": datetime.now(UTC) - 2 * MIN_ABSENCE}

    assert connector.sync.confirm_gone(["2"], absent_since=ages) == set()


# --- next links ---------------------------------------------------------------


@pytest.mark.parametrize(
    "link",
    ["https://evil.example.com/rest/api/content/search", "/rest/api/start"],
    ids=["off origin", "repeated"],
)
def test_a_bad_next_link_fails_the_listing(link: str) -> None:
    def get(url: str, params: dict | None) -> dict:
        return {"results": [], "_links": {"next": link}}

    root = "https://wiki.example.com"
    with pytest.raises(IncompleteReadError):
        list(follow_next(get, f"{root}/rest/api/start", None, root))


def test_an_absolute_same_origin_next_link_is_followed() -> None:
    root = "https://wiki.example.com"
    assert resolve_link(f"{root}/rest/api/x?cursor=2", root) == (
        f"{root}/rest/api/x?cursor=2"
    )
