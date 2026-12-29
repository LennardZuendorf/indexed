"""Partial sync of Outline: listing, fetch and deletion confirmation."""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timezone

import pytest
from loguru import logger

from indexed.connectors.outline.outline_document_reader import (
    OutlineAPIError,
    OutlineDocumentReader,
)
from indexed.connectors.outline.outline_sync import OutlineSync
from indexed.utils.strict_reads import IncompleteReadError, strict_reads

from ._fake_outline import URL, FakeOutline


@pytest.fixture
def server() -> Generator[FakeOutline]:
    fake = FakeOutline("col-a", "col-b")
    with fake.installed():
        yield fake


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []

    async def asleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr("time.sleep", waited.append)
    monkeypatch.setattr("asyncio.sleep", asleep)
    return waited


def _sync(**kwargs: object) -> OutlineSync:
    kwargs.setdefault("retry_delay", 0.0)
    return OutlineSync(OutlineDocumentReader(URL, "token", **kwargs))  # type: ignore[arg-type]


def _confirm(sync: OutlineSync, *ids: str) -> set[str]:
    now = datetime.now(timezone.utc)
    with strict_reads():
        return sync.confirm_gone(list(ids), absent_since=dict.fromkeys(ids, now))


# --- listing ----------------------------------------------------------------


def test_listing_proves_identity_first(server: FakeOutline) -> None:
    server.add("d1")
    _sync().listing(set())
    assert server.calls[0][0] == "auth.info"


@pytest.mark.parametrize("answer", [{"data": {}}, {}, {"data": {"user": None}}])
def test_anonymous_identity_raises(server: FakeOutline, answer: dict) -> None:
    server.fail("auth.info", 200, answer)
    with pytest.raises(IncompleteReadError, match="identity"):
        _sync().listing(set())
    assert server.requested("documents.list") == []


def test_rejected_token_raises(server: FakeOutline) -> None:
    server.fail("auth.info", 401, {"error": "authentication_required"})
    with pytest.raises(OutlineAPIError):
        _sync().listing(set())


def test_identity_refusal_names_the_missing_scope(server: FakeOutline) -> None:
    server.allowed_methods = {"collections.list", "documents.list"}
    with pytest.raises(IncompleteReadError, match=r"auth\.info.*auth:read"):
        _sync().listing(set())


def test_listing_has_tokens_and_containers(server: FakeOutline) -> None:
    server.add("d1", "col-a")
    server.add("d2", "col-b", updatedAt="2026-02-09T00:00:00.000Z")
    server.add("gone", deletedAt="2026-02-01T00:00:00.000Z")
    listing = _sync().listing(set())
    assert listing.items == {
        "d1": "2026-02-01T00:00:00.000Z",
        "d2": "2026-02-09T00:00:00.000Z",
    }
    assert listing.containers == {"d1": "col-a", "d2": "col-b"}
    assert listing.missing == frozenset()
    assert server.requested("documents.info") == []


@pytest.mark.parametrize(("count", "pages"), [(7, 3), (6, 3), (0, 1)])
def test_listing_pages_without_a_total(
    server: FakeOutline, count: int, pages: int
) -> None:
    for i in range(count):
        server.add(f"d{i}")
    listing = _sync(batch_size=3, collection_ids=["col-a"]).listing(set())
    assert len(listing.items) == count
    assert len(server.requested("documents.list")) == pages


def test_listing_sorts_by_creation_so_edits_move_nothing(server: FakeOutline) -> None:
    server.add("d1")
    _sync(collection_ids=["col-a"]).listing(set())
    body = server.requested("documents.list")[0]
    assert (body["sort"], body["direction"]) == ("createdAt", "ASC")


def test_page_size_is_capped_at_the_server_maximum(server: FakeOutline) -> None:
    server.add("d1")
    assert _sync(batch_size=250).listing(set()).items
    assert server.requested("documents.list")[0]["limit"] == 100


def test_collections_are_paged_without_a_total(server: FakeOutline) -> None:
    server.collections = [f"c{i:03d}" for i in range(150)]
    server.add("d1", "c149")
    assert list(_sync().listing(set()).items) == ["d1"]


@pytest.mark.parametrize("answer", [{}, {"data": None}, {"data": [{}]}])
def test_malformed_page_raises(server: FakeOutline, answer: dict) -> None:
    server.fail("documents.list", 200, answer)
    with pytest.raises(IncompleteReadError):
        _sync().listing(set())


def test_repeated_page_raises(server: FakeOutline) -> None:
    server.add("d1")
    server.add("d2")
    page = {"data": [server.docs["d1"], server.docs["d2"]]}
    server.fail("documents.list", 200, page, times=2)
    with pytest.raises(IncompleteReadError, match="repeated"):
        _sync(batch_size=2).listing(set())


def test_unreadable_page_raises(server: FakeOutline) -> None:
    server.fail("documents.list", 403, {"error": "authorization_error"})
    with pytest.raises(OutlineAPIError):
        _sync().listing(set())


def test_configured_collection_that_is_gone_is_missing(server: FakeOutline) -> None:
    server.add("d1", "col-a")
    listing = _sync(collection_ids=["COL-A", "col-x"]).listing(set())
    assert listing.missing == frozenset({"col-x"})
    assert listing.containers == {"d1": "COL-A"}


def test_listing_honours_retry_after(server: FakeOutline, sleeps: list) -> None:
    server.add("d1")
    server.fail("documents.list", 429, {}, {"Retry-After": "7"})
    assert _sync().listing(set()).items
    assert 7 in sleeps


# --- fetch ------------------------------------------------------------------


def _fetch(sync: OutlineSync, *ids: str) -> dict:
    sync.listing(set())
    return {f.doc_id: f for f in sync.fetch(list(ids))}


def test_fetch_reads_only_the_requested_documents(server: FakeOutline) -> None:
    server.add("d1")
    server.add("d2")
    got = _fetch(_sync(), "d2")
    assert server.fetched() == ["d2"]
    assert got["d2"].complete
    assert got["d2"].raw["document"]["text"] == "Body of d2."


@pytest.mark.parametrize(
    "change",
    [
        {"archivedAt": "2026-02-02T00:00:00Z"},
        {"deletedAt": "2026-02-02T00:00:00Z"},
        {"publishedAt": None},
        {"collectionId": "elsewhere"},
        None,
    ],
)
def test_document_gone_since_the_listing_is_not_yielded(
    server: FakeOutline, change: dict | None
) -> None:
    server.add("d1")
    sync = _sync()
    sync.listing(set())
    if change is None:
        del server.docs["d1"]
    else:
        server.docs["d1"].update(change)
    with strict_reads():
        assert list(sync.fetch(["d1"])) == []


def test_unreadable_document_raises_when_strict(
    server: FakeOutline, sleeps: list
) -> None:
    server.add("d1")
    sync = _sync()
    sync.listing(set())
    server.fail("documents.info", 500, {}, times=3)
    with strict_reads(), pytest.raises(IncompleteReadError):
        list(sync.fetch(["d1"]))
    server.fail("documents.info", 500, {}, times=3)
    assert list(sync.fetch(["d1"])) == []


def test_fetch_waits_out_a_rate_limit(server: FakeOutline, sleeps: list) -> None:
    server.add("d1")
    server.fail("documents.info", 429, {}, {"Retry-After": "9"})
    assert list(_fetch(_sync(), "d1")) == ["d1"]
    assert 9 in sleeps


def test_attachment_list_is_followed_past_the_first_page(server: FakeOutline) -> None:
    server.add("d1")
    server.attachments["d1"] = [
        {"id": f"a{i:03d}", "name": f"a{i}.txt"} for i in range(101)
    ]
    assert len(_fetch(_sync(), "d1")["d1"].raw["attachments"]) == 101


@pytest.mark.parametrize(
    ("method", "status", "complete"),
    [
        ("attachments.list", 500, False),
        ("attachments.redirect", 500, False),
        ("attachments.redirect", 401, False),
        ("attachments.redirect", 403, True),
        ("attachments.redirect", 404, True),
    ],
)
def test_attachment_failure_and_completeness(
    server: FakeOutline, method: str, status: int, complete: bool
) -> None:
    server.add("d1")
    server.attachments["d1"] = [{"id": "a1", "name": "a.txt"}]
    server.fail(method, status, {})
    assert _fetch(_sync(), "d1")["d1"].complete is complete


def test_refused_attachment_list_names_the_scope(server: FakeOutline) -> None:
    server.add("d1")
    sync = _sync()
    sync.listing(set())
    server.fail("attachments.list", 403, {"error": "authorization_error"}, times=2)
    message = r"attachments\.list.*attachments:read"
    with strict_reads(), pytest.raises(IncompleteReadError, match=message):
        list(sync.fetch(["d1"]))
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING")
    try:
        assert [f.complete for f in sync.fetch(["d1"])] == [False]
    finally:
        logger.remove(sink)
    assert any("attachments:read" in line for line in warnings)


# --- confirm_gone -------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"archivedAt": "2026-02-02T00:00:00Z"},
        {"deletedAt": "2026-02-02T00:00:00Z"},
        {"publishedAt": None},
        {"collectionId": "col-b"},
        {"collectionId": None},
    ],
    ids=["archived", "trashed", "unpublished", "moved-out", "no-collection"],
)
def test_confirms_a_document_that_left_the_query(
    server: FakeOutline, change: dict
) -> None:
    server.add("d1")
    server.add("d2", **change)
    sync = _sync(collection_ids=["col-a"])
    sync.listing({"d1", "d2"})
    assert _confirm(sync, "d2") == {"d2"}


def test_confirms_a_permanently_deleted_document(server: FakeOutline) -> None:
    sync = _sync()
    sync.listing({"d1"})
    assert _confirm(sync, "d1") == {"d1"}


def test_document_the_listing_skipped_is_kept(server: FakeOutline) -> None:
    server.add("d1")
    server.add("d2", "col-b")
    server.hidden = {"d1", "d2"}
    sync = _sync()
    sync.listing({"d1", "d2"})
    assert _confirm(sync, "d1", "d2") == set()


def test_refused_document_is_kept_with_a_warning(server: FakeOutline) -> None:
    # The same answer for trashed (read-only token) and for lost access.
    server.add("d1")
    server.add("d2")
    server.forbidden = {"d2"}
    sync = _sync()
    sync.listing({"d1", "d2"})
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING")
    try:
        assert _confirm(sync, "d1", "d2") == set()
    finally:
        logger.remove(sink)
    assert any("d2" in line and "403" in line for line in warnings)


def test_key_that_cannot_call_info_deletes_nothing(server: FakeOutline) -> None:
    server.add("d1")
    server.add("d2")
    server.hidden = {"d2"}
    server.allowed_methods = {"auth.info", "collections.list", "documents.list"}
    sync = _sync()
    sync.listing({"d1", "d2"})
    assert _confirm(sync, "d2") == set()


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (404, None),
        (404, {"error": "something_else"}),
        (403, {"error": "user_suspended"}),
        (403, None),
        (402, {"error": "payment_required"}),
        (500, {"error": "internal_error"}),
        (200, {}),
        (200, {"data": {"id": "other", "archivedAt": "2026-01-01"}}),
    ],
)
def test_inconclusive_answer_deletes_nothing(
    server: FakeOutline, sleeps: list, status: int, payload: dict | None
) -> None:
    server.add("d1")
    sync = _sync()
    sync.listing({"d1", "d2"})
    server.fail("documents.info", status, payload, times=3)
    assert _confirm(sync, "d2") == set()


@pytest.mark.parametrize("status", [401, 429, 502, 503])
def test_global_failure_raises(server: FakeOutline, sleeps: list, status: int) -> None:
    sync = _sync()
    sync.listing({"d1"})
    server.fail("documents.info", status, {}, times=3)
    with pytest.raises(OutlineAPIError):
        _confirm(sync, "d1")


def test_container_of_cannot_tell(server: FakeOutline) -> None:
    assert _sync().container_of("d1", "/doc/title-abc") is None
    assert server.calls == []


def test_collection_the_listing_skipped_deletes_nothing(server: FakeOutline) -> None:
    server.add("d1", "col-a")
    server.add("d2", "col-b")
    server.fail("collections.list", 200, {"data": [{"id": "col-a"}]})
    sync = _sync()
    assert list(sync.listing({"d1", "d2"}).items) == ["d1"]
    assert _confirm(sync, "d2") == set()
