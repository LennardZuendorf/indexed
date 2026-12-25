"""Notion on the partial-sync contract: deletion guard, confirmation, completeness."""

import socket
from datetime import datetime, timezone

import httpx
import pytest

from indexed.connectors._incremental import incremental_blocker
from indexed.connectors.notion.notion_document_reader import (
    NotionDocumentReader,
    _notion_hosted,
)
from indexed.connectors.notion.notion_sync import NotionSync
from indexed.core.errors import UnsafeDeletionError
from indexed.utils.strict_reads import IncompleteReadError, strict_reads

from .test_connector import (
    Collection,
    collection,
    fake,
    fetched,
    resolver,
    warnings,
)

__all__ = ["collection", "fake", "resolver", "warnings"]  # fixtures

_TOKEN = "secret-token"


def pages(fake, count, *, parent=None) -> list[str]:
    return [
        fake.add_page(f"p{i}", parent=parent, markdown=f"text {i}")
        for i in range(count)
    ]


def sync_state(collection: Collection) -> dict:
    import json

    return json.loads((collection.directory / "sync_state.json").read_text())


def snapshot(collection: Collection) -> tuple:
    return collection.texts(), collection.state(), sync_state(collection)


def sync_of(fake) -> NotionSync:
    reader = NotionDocumentReader(_TOKEN, transport=fake.transport)
    return NotionSync(reader, None)


def test_notion_is_incremental():
    assert incremental_blocker({"type": "notion"}) is None


def test_create_writes_a_token_and_container_per_page(fake, collection):
    root = fake.add_page("Root", markdown="root text")
    child = fake.add_page("Child", parent=root, markdown="child text")

    collection.create()

    state = sync_state(collection)
    assert set(state["tokens"]) == {root, child}
    assert state["containers"] == {root: root, child: root}


@pytest.mark.parametrize("lost", [20, 25])
def test_mass_deletion_is_refused_until_allowed(fake, collection, lost):
    all_pages = pages(fake, 25)
    collection.create()
    before = snapshot(collection)

    for page in all_pages[:lost]:
        fake.unshare(page)
    with pytest.raises(Exception, match="--allow-deletions") as refused:
        collection.update()

    assert isinstance(refused.value.__cause__ or refused.value, UnsafeDeletionError)
    assert snapshot(collection) == before

    collection.update(allow_deletions=True)

    assert set(collection.texts()) == set(all_pages[lost:])
    assert set(collection.state()["pages"]) == set(all_pages[lost:])


@pytest.mark.parametrize("legacy", [False, True])
def test_a_vanished_subtree_is_refused(fake, collection, legacy):
    pages(fake, 30)
    root = fake.add_page("Root")
    subtree = [root, *pages(fake, 20, parent=root)]
    collection.create()
    if legacy:  # containers then come from notion_state.json
        (collection.directory / "sync_state.json").unlink()

    for page in subtree:
        fake.unshare(page)
    with pytest.raises(Exception, match="is gone"):
        collection.update()

    assert set(subtree) <= set(collection.texts())


def test_collection_without_sync_state_fetches_everything_once(fake, collection):
    kept, gone = pages(fake, 2)
    collection.create()
    (collection.directory / "sync_state.json").unlink()
    fake.unshare(gone)
    fake.requests.clear()

    collection.update()

    assert fetched(fake) == [kept]
    assert set(collection.texts()) == {kept}


def test_recent_edit_is_fetched_once_more(fake, collection):
    page = fake.add_page("a", markdown="text")
    now = datetime.now(timezone.utc)
    fake.objects[page]["last_edited_time"] = now.strftime("%Y-%m-%dT%H:%M:00.000Z")
    collection.create()
    fake.requests.clear()

    collection.update()

    assert fetched(fake) == [page]


def test_new_relation_target_is_not_refetched_for_ever(fake, collection):
    target = fake.add_page("Target")
    page = fake.add_page("a")
    collection.create()
    relation = {"id": "rel", "type": "relation", "relation": [{"id": target}]}
    fake.edit(page, properties={"Blocks": relation})
    collection.update()
    fake.requests.clear()

    collection.update()

    assert fetched(fake) == []


def test_indexed_page_missing_from_notion_state_is_asked_for(fake, collection):
    """A crash before post_run leaves notion_state.json one run behind."""
    old = fake.add_page("Old", markdown="old")
    collection.create()
    state = (collection.directory / "notion_state.json").read_bytes()
    new = fake.add_page("New", markdown="new")
    collection.update()
    (collection.directory / "notion_state.json").write_bytes(state)
    fake.hide_from_search(new)

    collection.update()

    assert set(collection.texts()) == {old, new}

    fake.trash(new)
    collection.update()

    assert set(collection.texts()) == {old}


def test_confirm_gone_asks_again(fake):
    trashed, unshared, restored = pages(fake, 3)
    fake.trash(trashed)
    fake.trash(restored)
    fake.unshare(unshared)
    sync = sync_of(fake)
    ids = [trashed, unshared, restored]
    sync.listing(set(ids))
    fake.objects[restored]["in_trash"] = False

    assert sync.confirm_gone(ids, absent_since={}) == {trashed, unshared}


def test_confirm_gone_raises_on_a_failed_lookup(fake):
    page = fake.add_page("a")
    sync = sync_of(fake)
    sync.listing({page})
    fake.fail(f"pages/{page}", 401, "unauthorized")

    with pytest.raises(Exception, match="unauthorized"):
        sync.confirm_gone([page], absent_since={})


def test_cut_off_query_changes_nothing_and_names_the_remedy(fake, collection):
    _, data_source = fake.add_database("Tasks")
    rows = pages(fake, 3, parent=data_source)
    collection.create()
    before = snapshot(collection)

    fake.query_limit = 2
    fake.edit(rows[0], markdown="changed")
    with pytest.raises(
        Exception, match="database_filters.*create the collection again"
    ):
        collection.update()

    assert snapshot(collection) == before


def test_cut_off_search_warns_and_deletes_nothing_unasked(fake, collection, warnings):
    old, hidden = pages(fake, 2)
    fake.search_incomplete = True
    collection.create()
    fake.hide_from_search(hidden)
    fake.edit(old, markdown="changed")

    with strict_reads():
        collection.update()

    assert set(collection.texts()) == {old, hidden}
    assert "changed" in collection.texts()[old]
    assert any("result limit" in line for line in warnings)


def test_failed_page_fails_a_strict_update(fake, collection):
    page = fake.add_page("a", markdown="first words")
    collection.create()
    before = snapshot(collection)

    fake.edit(page, markdown="second words")
    fake.fail(f"{page}/markdown", 500, "internal_server_error", times=6)
    with strict_reads(), pytest.raises(Exception, match=page):
        collection.update()

    assert snapshot(collection) == before


@pytest.mark.parametrize("how", ["trash", "unshare"])
def test_page_gone_between_listing_and_fetch_is_no_failure(fake, how):
    page = fake.add_page("a")
    sync = sync_of(fake)
    sync.listing(set())
    getattr(fake, how)(page)
    fake.fail(f"{page}/markdown", 404, "object_not_found")

    with strict_reads():
        assert list(sync.fetch([page])) == []


def test_unreadable_content_of_an_existing_page_is_a_failure(fake):
    page = fake.add_page("a")
    sync = sync_of(fake)
    sync.listing(set())
    fake.fail(f"{page}/markdown", 404, "object_not_found")

    with strict_reads(), pytest.raises(IncompleteReadError, match=page):
        list(sync.fetch([page]))


@pytest.mark.parametrize("status", [503, 408])
def test_transient_attachment_failure_keeps_the_good_page(
    fake, collection, monkeypatch, status
):
    url = fake.add_file("notes.txt", b"attached words")
    page = fake.add_page("a", markdown=f'<file source="{url}">n</file>')
    collection.create()
    before = snapshot(collection)

    fake.edit(page, markdown=f'changed <file source="{url}">n</file>')
    original = fake.transport.handler

    def serve(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "file.notion.so":
            return httpx.Response(status)
        return original(request)

    monkeypatch.setattr(fake.transport, "handler", serve)
    with strict_reads(), pytest.raises(Exception, match="read in part"):
        collection.update()

    assert snapshot(collection) == before

    collection.update()  # a manual update publishes it, and fetches it again

    assert page not in sync_state(collection)["tokens"]


def test_failed_comment_read_keeps_the_good_page(fake, collection):
    page = fake.add_page("a", markdown="first words")
    fake.add_comment(page, "a remark")
    collection.create()
    before = snapshot(collection)

    fake.edit(page, markdown="second words")
    fake.fail("comments", 500, "internal_server_error", times=6)
    with strict_reads(), pytest.raises(Exception, match=page):
        collection.update()

    assert snapshot(collection) == before


def test_cut_off_content_gets_no_token(fake, collection, monkeypatch):
    page = fake.add_page("a", markdown="start")
    original = fake.transport.handler

    def serve(request: httpx.Request) -> httpx.Response:
        response = original(request)
        if request.url.path.endswith("/markdown"):
            body = {**response.json(), "truncated": True, "unknown_block_ids": []}
            return httpx.Response(200, json=body)
        return response

    monkeypatch.setattr(fake.transport, "handler", serve)
    collection.create()

    assert sync_state(collection)["tokens"] == {}
    fake.requests.clear()
    collection.update()
    assert page in fetched(fake)
    with strict_reads(), pytest.raises(Exception, match="read in part"):
        collection.update()


def test_block_without_markdown_is_complete(fake, collection, warnings):
    page = fake.add_page("a", markdown="start")
    block = fake.add_block("toggle", parent=page)
    fake.unknown[page] = [block]
    fake.fail(f"{block}/markdown", 400, "validation_error")

    with strict_reads():
        collection.create()

    assert set(sync_state(collection)["tokens"]) == {page}
    assert any("incomplete" in line for line in warnings)


def test_every_page_gone_is_refused_until_allowed(fake, collection):
    all_pages = pages(fake, 2)
    collection.create()
    before = snapshot(collection)
    for page in all_pages:
        fake.unshare(page)

    with pytest.raises(Exception, match="lists nothing"):
        collection.update()
    assert snapshot(collection) == before


def filtered(fake, count):
    database, data_source = fake.add_database("Tasks")
    done = {"Status": {"id": "s", "type": "status", "status": {"name": "Done"}}}
    rows = [
        fake.add_page(f"row{i}", parent=data_source, properties=done)
        for i in range(count)
    ]
    condition = {"property": "Status", "status": {"does_not_equal": "Draft"}}
    return rows, {database: condition}


def drop_from_next_query(fake, monkeypatch, ids) -> None:
    """The query index lags: its next answer leaves ``ids`` out."""
    original = fake.transport.handler
    pending = [set(ids)]

    def serve(request: httpx.Request) -> httpx.Response:
        response = original(request)
        if request.url.path.endswith("/query") and pending:
            out = pending.pop()
            body = response.json()
            body["results"] = [r for r in body["results"] if r["id"] not in out]
            return httpx.Response(200, json=body)
        return response

    monkeypatch.setattr(fake.transport, "handler", serve)


def queries(fake) -> int:
    return sum(r.url.path.endswith("/query") for r in fake.requests)


def test_row_missing_from_one_query_is_not_deleted(fake, collection, monkeypatch):
    rows, filters = filtered(fake, 3)
    collection.create(database_filters=filters)

    drop_from_next_query(fake, monkeypatch, rows[:2])
    fake.requests.clear()
    collection.update()

    assert set(collection.texts()) == set(rows)
    assert queries(fake) == 2  # the listing's and one confirmation
    assert set(collection.state()["pages"]) == set(rows)


def test_row_absent_from_both_queries_is_deleted(fake, collection):
    rows, filters = filtered(fake, 3)
    child = fake.add_page("child", parent=rows[0])
    collection.create(database_filters=filters)

    draft = {"Status": {"id": "s", "type": "status", "status": {"name": "Draft"}}}
    fake.edit(rows[0], properties=draft)
    collection.update()

    assert set(collection.texts()) == set(rows[1:])
    assert child not in collection.texts()


@pytest.mark.parametrize(
    "case", ["trashed ancestor", "excluded", "outside roots", "unreadable parent"]
)
def test_confirm_gone_judges_a_live_page_from_fresh_reads(fake, case):
    root = fake.add_page("Root")
    parent = fake.add_page("Parent", parent=root)
    page = fake.add_page("Page", parent=parent)
    other = fake.add_page("Other")
    options = {
        "excluded": {"exclude": [parent]},
        "outside roots": {"pages": [other]},
        "unreadable parent": {"pages": [root]},
    }.get(case, {})
    reader = NotionDocumentReader(_TOKEN, transport=fake.transport, **options)
    sync = NotionSync(reader, None)
    sync.listing({page})
    if case == "trashed ancestor":
        fake.trash(root)
    if case == "unreadable parent":
        fake.unshare(parent)

    gone = sync.confirm_gone([page], absent_since={})

    assert gone == (set() if case == "unreadable parent" else {page})


@pytest.mark.parametrize("case", ["ancestor restored", "moved into scope"])
def test_confirm_gone_keeps_a_page_that_is_back(fake, case):
    root = fake.add_page("Root")
    outside = fake.add_page("Outside")
    page = fake.add_page("Page", parent=root if case != "moved into scope" else outside)
    if case == "ancestor restored":
        fake.trash(root)
        options = {}
    else:
        options = {"pages": [root]}
    reader = NotionDocumentReader(_TOKEN, transport=fake.transport, **options)
    sync = NotionSync(reader, None)
    sync.listing({page})

    fake.objects[root]["in_trash"] = False
    fake.objects[page]["parent"] = {"type": "page_id", "page_id": root}

    assert sync.confirm_gone([page], absent_since={}) == set()


@pytest.mark.parametrize(
    "url,failure",
    [
        ("https://cdn.test/a.png", 401),
        ("https://cdn.test/a.png", 503),
        ("https://cdn.test/a.png", httpx.ConnectError),
        ("https://gone.test/a.png", None),
        ("https://[bad/a.png", None),
    ],
)
def test_a_failing_external_image_is_lasting(fake, url, failure):
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.notion.com":
            return fake.transport.handler(request)
        if isinstance(failure, int):
            return httpx.Response(failure)
        raise failure("refused")

    page = fake.add_page("a", markdown=f"![a]({url})")
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert doc["attachments"] == []
    assert reader.fetched[page].last_edited_time


@pytest.mark.parametrize(
    "host",
    [
        "file.notion.so",
        "prod-files-secure.s3.us-west-2.amazonaws.com",
        "s3.us-west-2.amazonaws.com/secure.notion-static.com",
    ],
)
@pytest.mark.parametrize("failure", [401, 503, httpx.ConnectError, "unknown host"])
def test_a_failing_notion_file_is_transient(fake, monkeypatch, host, failure):
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.notion.com":
            return fake.transport.handler(request)
        if isinstance(failure, int):
            return httpx.Response(failure)
        raise failure("refused")

    if failure == "unknown host":

        def unknown(*args, **kwargs):
            raise socket.gaierror(socket.EAI_NONAME, "unknown")

        monkeypatch.setattr(socket, "getaddrinfo", unknown)
    page = fake.add_page("a", markdown=f"![a](https://{host}/a.png?X-Amz-Signature=s)")
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert reader.fetched[page].last_edited_time == ""


@pytest.mark.parametrize("tag", ["file", "pdf"])
@pytest.mark.parametrize(
    "url,failure",
    [
        ("https://cdn.test/a.pdf", 401),
        ("https://cdn.test/a.pdf", 503),
        ("https://cdn.test/a.pdf?X-Amz-Signature=s", httpx.ConnectError),
        ("https://gone.test/a.pdf", None),
    ],
)
def test_a_failing_external_file_is_lasting(fake, tag, url, failure):
    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.notion.com":
            return fake.transport.handler(request)
        if isinstance(failure, int):
            return httpx.Response(failure)
        raise failure("refused")

    page = fake.add_page("a", markdown=f'<{tag} source="{url}">A</{tag}>')
    reader = NotionDocumentReader(_TOKEN, transport=httpx.MockTransport(serve))

    [doc] = reader.read_all_documents()

    assert doc["attachments"] == []
    assert reader.fetched[page].last_edited_time


@pytest.mark.parametrize(
    "url,hosted",
    [
        ("https://s3.us-west-2.amazonaws.com/secure.notion-static.com/a.png", True),
        ("https://secure.notion-static.com.s3.us-west-2.amazonaws.com/a.png", True),
        ("https://s3.amazonaws.com/other/secure.notion-static.com/a.png", False),
        ("https://bucket.s3.amazonaws.com/secure.notion-static.com.png", False),
    ],
)
def test_the_notion_bucket_is_matched_by_position(url, hosted):
    assert _notion_hosted(url) is hosted
