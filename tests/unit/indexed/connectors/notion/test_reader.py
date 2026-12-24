import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from loguru import logger

from indexed.connectors.notion.notion_document_reader import (
    NotionAPIError,
    NotionDocumentReader,
)
from indexed.utils import retry

from .fake_notion import FakeNotion


@pytest.fixture
def fake() -> FakeNotion:
    return FakeNotion()


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(retry.time, "sleep", waited.append)
    return waited


@pytest.fixture
def warnings():
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
    yield messages
    logger.remove(sink)


def make_reader(fake: FakeNotion, **options) -> NotionDocumentReader:
    return NotionDocumentReader("secret-token", transport=fake.transport, **options)


def test_search_follows_cursors(fake):
    ids = [fake.add_page(f"p{i}") for i in range(5)]
    _, source = fake.add_database("db")

    found = make_reader(fake, batch_size=2).search_objects()

    assert [o["id"] for o in found] == [*ids, source]
    assert len(fake.requests) == 3


def test_missing_page_is_none(fake):
    reader = make_reader(fake)
    missing = "11111111-1111-1111-1111-111111111111"

    for get in (
        reader.page,
        reader.database,
        reader.data_source,
        reader.block,
        reader.markdown,
    ):
        assert get(missing) is None


def test_objects_are_retrieved(fake):
    page = fake.add_page("p", markdown="# Hi")
    database, source = fake.add_database("db")
    reader = make_reader(fake)

    assert reader.page(page)["id"] == page
    assert reader.block(page)["id"] == page
    assert reader.database(database)["data_sources"][0]["id"] == source
    assert reader.data_source(source)["id"] == source
    assert reader.markdown(page)["markdown"] == "# Hi"


@pytest.mark.parametrize(
    "status, code", [(401, "unauthorized"), (403, "restricted_resource")]
)
def test_forbidden_raises(fake, sleeps, status, code):
    page = fake.add_page("p")
    fake.fail(page, status, code)

    with pytest.raises(NotionAPIError) as error:
        make_reader(fake).page(page)

    assert (error.value.status_code, error.value.code) == (status, code)
    assert len(fake.requests) == 1 and not sleeps


def test_comments_follow_cursors(fake):
    page = fake.add_page("p")
    for text in ("a", "b", "c"):
        fake.add_comment(page, text)

    comments = make_reader(fake, batch_size=2).comments(page)

    assert [c["rich_text"][0]["plain_text"] for c in comments] == ["a", "b", "c"]


def test_forbidden_comments_warn_once(fake, warnings):
    pages = [fake.add_page("a"), fake.add_page("b")]
    fake.fail("comments", 403, "restricted_resource", times=2)
    reader = make_reader(fake)

    assert [reader.comments(page) for page in pages] == [[], []]
    assert len([w for w in warnings if "comment" in w]) == 1
    assert len(fake.requests) == 1


def test_unauthorized_comments_raise(fake):
    page = fake.add_page("p")
    fake.fail("comments", 401, "unauthorized")

    with pytest.raises(NotionAPIError):
        make_reader(fake).comments(page)


def test_concurrent_forbidden_comments_warn_once(fake, warnings):
    pages = [fake.add_page("a"), fake.add_page("b")]
    fake.fail("comments", 403, "restricted_resource", times=2)
    both_refused = threading.Barrier(2, timeout=5)

    def handle(request):
        response = fake.transport.handle_request(request)
        both_refused.wait()
        return response

    reader = NotionDocumentReader("t", transport=httpx.MockTransport(handle))
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(reader.comments, pages)) == [[], []]

    assert len([w for w in warnings if "comment" in w]) == 1


def test_undecodable_response_is_a_connection_error(fake, sleeps):
    fake.fail("users/me", exc=httpx.DecodingError("boom"), times=99)

    with pytest.raises(ConnectionError, match="DecodingError"):
        make_reader(fake).workspace()


@pytest.mark.parametrize("status, code", [(429, "rate_limited"), (529, "overloaded")])
def test_rate_limit_waits_and_retries(fake, sleeps, status, code):
    page = fake.add_page("p")
    fake.fail(page, status, code, headers={"Retry-After": "7"})

    assert make_reader(fake).page(page)["id"] == page
    assert sleeps == [7.0]


def test_rate_limit_outlasting_retries_raises(fake, sleeps):
    page = fake.add_page("p")
    fake.fail(page, 429, "rate_limited", times=99)

    with pytest.raises(NotionAPIError) as error:
        make_reader(fake).page(page)

    assert error.value.status_code == 429
    assert len(fake.requests) == 6  # the SDK adds no retries of its own


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
def test_network_failures_are_retried(fake, sleeps, failure):
    page = fake.add_page("p")
    fake.fail(page, exc=failure("boom"), times=2)

    assert make_reader(fake).page(page)["id"] == page
    assert len(sleeps) == 2


@pytest.mark.parametrize(
    "failure, raised",
    [(httpx.ConnectError, ConnectionError), (httpx.ReadTimeout, TimeoutError)],
)
def test_lasting_network_failure_raises(fake, sleeps, failure, raised):
    fake.fail("users/me", exc=failure("Bearer secret-token"), times=99)

    with pytest.raises(raised) as error:
        make_reader(fake).workspace()

    assert "secret-token" not in str(error.value)


def test_requests_pin_version_and_markdown_v2(fake):
    page = fake.add_page("p")

    make_reader(fake).markdown(page)

    request = fake.requests[0]
    assert request.headers["Notion-Version"] == "2026-03-11"
    assert request.headers["Authorization"] == "Bearer secret-token"
    assert request.url.params["markdown_version"] == "v2"


def _rows(fake) -> tuple[str, str, list[str]]:
    database, source = fake.add_database("db")
    ids = [
        fake.add_page(
            name,
            parent=source,
            properties={
                "Status": {"id": "s", "type": "status", "status": {"name": name}}
            },
        )
        for name in ("Draft", "Done", "Done")
    ]
    return database, source, ids


def test_query_passes_filter(fake):
    _, source, ids = _rows(fake)
    wanted = {"property": "Status", "status": {"does_not_equal": "Draft"}}

    rows, complete = make_reader(fake, batch_size=1).data_source_rows(source, wanted)

    assert [r["id"] for r in rows] == ids[1:] and complete
    assert [json.loads(r.content)["filter"] for r in fake.requests] == [wanted] * 2


def test_query_without_filter_sends_none(fake):
    _, source, ids = _rows(fake)

    rows, _ = make_reader(fake).data_source_rows(source, None)

    assert len(rows) == 3
    assert "filter" not in json.loads(fake.requests[0].content)


def test_query_limit_reports_incomplete(fake, warnings):
    _, source, _ = _rows(fake)
    fake.query_limit = 2

    rows, complete = make_reader(fake).data_source_rows(source, None)

    assert len(rows) == 2 and not complete
    assert any(source in w for w in warnings)


def test_rejected_filter_names_database(fake):
    database, source, _ = _rows(fake)

    with pytest.raises(NotionAPIError, match=database):
        make_reader(fake).data_source_rows(
            source, {"property": "Nope", "status": {"equals": "x"}}
        )


def test_relation_ids_follow_cursors(fake):
    related = [{"id": f"r{i}"} for i in range(3)]
    page = fake.add_page(
        "p",
        properties={"Rel": {"id": "abc", "type": "relation", "relation": related}},
    )

    ids = make_reader(fake, batch_size=2).relation_ids(page, "abc")

    assert ids == ["r0", "r1", "r2"]


def test_workspace_falls_back_to_bot_id(fake):
    assert make_reader(fake).workspace() == fake.workspace_id
    fake.workspace_id = None
    assert make_reader(fake).workspace().endswith("bb")
