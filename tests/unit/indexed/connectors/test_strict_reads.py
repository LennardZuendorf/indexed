"""Under strict reads no reader drops content; off, each behaves as before."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from indexed.connectors.confluence.async_confluence_cloud_reader import (
    AsyncConfluenceCloudDocumentReader,
)
from indexed.connectors.confluence.confluence_document_reader import (
    ConfluenceDocumentReader,
)
from indexed.connectors.github import queries
from indexed.connectors.github.github_graphql_reader import GitHubGraphQLReader
from indexed.connectors.jira.async_jira_cloud_reader import AsyncJiraCloudDocumentReader
from indexed.connectors.outline.outline_document_reader import OutlineDocumentReader
from indexed.utils.strict_reads import IncompleteReadError, strict_reads

from .github._fakes import FakeAsyncClient, FakeResponse

pytestmark = pytest.mark.connectors


def _response(status: int, payload: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status, json=payload or {}, request=httpx.Request("GET", "https://x.test")
    )


# --- Jira Cloud -----------------------------------------------------------------


def _jira_cloud() -> AsyncJiraCloudDocumentReader:
    return AsyncJiraCloudDocumentReader(
        base_url="https://acme.atlassian.net",
        query="project = ENG",
        email="a@b.c",
        api_token="t",
        batch_size=1,
    )


def _jira_pages(url: str, body: dict) -> dict:
    """The second page fails."""
    if body.get("nextPageToken"):
        raise RuntimeError("page gone")
    return {"issues": [{"key": "ENG-1"}], "nextPageToken": "p2"}


def test_jira_cloud_page_failure_is_skipped_when_off() -> None:
    reader = _jira_cloud()
    with patch.object(reader, "_post_with_retry", side_effect=_jira_pages):
        assert [i["key"] for i in reader.read_all_documents()] == ["ENG-1"]


def test_jira_cloud_page_failure_raises_when_strict() -> None:
    reader = _jira_cloud()
    with patch.object(reader, "_post_with_retry", side_effect=_jira_pages):
        with strict_reads(), pytest.raises(IncompleteReadError, match="project = ENG"):
            reader.read_all_documents()


# --- Confluence Cloud -----------------------------------------------------------


def _cloud_reader() -> AsyncConfluenceCloudDocumentReader:
    return AsyncConfluenceCloudDocumentReader(
        base_url="https://acme.atlassian.net",
        query="space = DEV",
        email="a@b.c",
        api_token="t",
        read_all_comments=True,
        number_of_retries=1,
        retry_delay=0,
    )


_CLOUD_PAGE = {"content": {"id": "42", "children": {"comment": {"size": 1}}}}


def _read_cloud(reader: AsyncConfluenceCloudDocumentReader) -> list[dict]:
    with (
        patch.object(reader, "_read_pages_sync", return_value=[_CLOUD_PAGE]),
        patch.object(reader, "get_json", side_effect=RuntimeError("down")),
    ):
        return list(reader.read_all_documents())


def test_confluence_cloud_comment_failure_is_empty_when_off() -> None:
    (doc,) = _read_cloud(_cloud_reader())
    assert doc["comments"] == []


def test_confluence_cloud_comment_failure_raises_when_strict() -> None:
    with strict_reads(), pytest.raises(IncompleteReadError, match="page 42"):
        _read_cloud(_cloud_reader())


# --- Confluence Server ----------------------------------------------------------


def _server_comments(url: str, params: dict) -> dict:
    raise RuntimeError("batch failed")


def _read_server_comments() -> list:
    reader = ConfluenceDocumentReader(
        base_url="https://c.example.com",
        query="space = DEV",
        token="t",
        read_all_comments=True,
        batch_size=2,
    )
    page = {"id": "7", "children": {"comment": {"size": 2}}}
    with (
        patch.object(
            reader, "_ConfluenceDocumentReader__read_items", return_value=[page]
        ),
        patch.object(
            reader,
            "_ConfluenceDocumentReader__request",
            side_effect=_server_comments,
        ),
    ):
        return list(reader.read_all_documents())[0]["comments"]


def test_confluence_server_comment_failure_fails_the_read_when_off() -> None:
    with pytest.raises(RuntimeError, match="batch failed"):
        _read_server_comments()


def test_confluence_server_comment_failure_raises_when_strict() -> None:
    with strict_reads(), pytest.raises(IncompleteReadError, match="page 7"):
        _read_server_comments()


# --- Outline --------------------------------------------------------------------


def _outline() -> OutlineDocumentReader:
    return OutlineDocumentReader(
        base_url="https://o.example.com",
        api_token="t",
        collection_ids=["col1"],
        include_attachments=False,
        number_of_retries=1,
        retry_delay=0,
    )


def _listing(docs: list, total: int) -> httpx.Response:
    return _response(200, {"data": docs, "pagination": {"total": total}})


def _read_outline_with_broken_body() -> list:
    reader = _outline()
    with (
        patch.object(
            reader, "_post_with_retry", return_value=_listing([{"id": "d1"}], 1)
        ),
        patch("httpx.AsyncClient.post", AsyncMock(return_value=_response(500))),
    ):
        return list(reader.read_all_documents())


def test_outline_body_failure_drops_the_document_when_off() -> None:
    assert _read_outline_with_broken_body() == []


def test_outline_body_failure_raises_when_strict() -> None:
    with strict_reads(), pytest.raises(IncompleteReadError, match="d1"):
        _read_outline_with_broken_body()


def _read_outline_with_overcounting_total() -> list:
    reader = _outline()
    body = _response(200, {"data": {"id": "d1"}})
    with (
        patch.object(
            reader, "_post_with_retry", return_value=_listing([{"id": "d1"}], 3)
        ),
        patch("httpx.AsyncClient.post", AsyncMock(return_value=body)),
    ):
        return list(reader.read_all_documents())


def test_outline_short_page_ends_the_listing_whatever_the_total_says() -> None:
    with strict_reads():
        assert len(_read_outline_with_overcounting_total()) == 1


# --- GitHub ---------------------------------------------------------------------


def _github_router(comment_page: dict):
    def router(body: dict) -> FakeResponse:
        if body["query"] == queries.COMMENT_PAGE_QUERY:
            return FakeResponse(200, comment_page)
        node = {
            "id": "I_1",
            "number": 1,
            "title": "t",
            "state": "OPEN",
            "url": "u",
            "updatedAt": "2026-06-20T10:00:00Z",
            "comments": {
                "nodes": [],
                "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
            },
        }
        issues = {"nodes": [node], "pageInfo": {"hasNextPage": False}}
        return FakeResponse(200, {"data": {"repository": {"issues": issues}}})

    return router


_GONE = {"data": {"node": None}, "errors": [{"type": "NOT_FOUND", "path": ["node"]}]}
_NO_CONNECTION = {"data": {"node": None}}


def _read_github(comment_page: dict) -> list[dict]:
    reader = GitHubGraphQLReader(
        graphql_url="https://api.github.com/graphql",
        token="t",
        host="github.com",
        repos=[("octo", "hello")],
        project=None,
        state="all",
        labels=None,
        include_pull_requests=False,
        include_comments=True,
    )
    router = _github_router(comment_page)
    with patch(
        "indexed.connectors.github.github_graphql_reader.httpx.AsyncClient",
        new=lambda **kw: FakeAsyncClient(router, **kw),
    ):
        return list(reader.read_all_documents())


@pytest.mark.parametrize("comment_page", [_GONE, _NO_CONNECTION])
def test_github_comment_page_failure_truncates_when_off(comment_page: dict) -> None:
    (doc,) = _read_github(comment_page)
    assert doc["commentsTruncated"] is True


@pytest.mark.parametrize("comment_page", [_GONE, _NO_CONNECTION])
def test_github_comment_page_failure_raises_when_strict(comment_page: dict) -> None:
    with strict_reads(), pytest.raises(IncompleteReadError, match="octo/hello#1"):
        _read_github(comment_page)


def _read_outline_without_data() -> list:
    reader = _outline()
    with (
        patch.object(
            reader, "_post_with_retry", return_value=_listing([{"id": "d1"}], 1)
        ),
        patch("httpx.AsyncClient.post", AsyncMock(return_value=_response(200))),
    ):
        return list(reader.read_all_documents())


def test_outline_reply_without_data_is_an_empty_document_when_off() -> None:
    assert _read_outline_without_data() == [{"document": {}, "attachments": []}]


def test_outline_reply_without_data_raises_when_strict() -> None:
    with strict_reads(), pytest.raises(IncompleteReadError, match="d1"):
        _read_outline_without_data()
