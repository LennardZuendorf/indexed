"""Attachments under strict reads: transient failures raise, lasting ones warn."""

import asyncio
import json
import traceback
from contextlib import AbstractContextManager, nullcontext
from unittest.mock import patch

import httpx
import pytest
import requests

from indexed.connectors.confluence.async_confluence_cloud_reader import (
    AsyncConfluenceCloudDocumentReader,
)
from indexed.connectors.confluence.confluence_document_reader import (
    ConfluenceDocumentReader,
)
from indexed.connectors.jira.async_jira_cloud_reader import AsyncJiraCloudDocumentReader
from indexed.connectors.jira.unified_jira_document_reader import (
    JiraAuthType,
    UnifiedJiraDocumentReader,
)
from indexed.connectors.outline.outline_document_reader import OutlineDocumentReader
from indexed.utils.strict_reads import IncompleteReadError, strict_reads

pytestmark = pytest.mark.connectors

_RAISING = ["timeout", 401, 408, 429, 500, 503]
_WARNING = [403, 404]


def _mode(strict: bool) -> AbstractContextManager[None]:
    return strict_reads() if strict else nullcontext()


def _async_response(outcome, url: str = "https://x.test") -> httpx.Response:
    if outcome == "timeout":
        raise httpx.ReadTimeout("slow")
    return httpx.Response(outcome, content=b"data", request=httpx.Request("GET", url))


def _sync_response(outcome) -> requests.Response:
    if outcome == "timeout":
        raise requests.ReadTimeout("slow")
    response = requests.Response()
    response.status_code = outcome
    response._content = b"data"
    return response


# --- each reader, one attachment that downloads with ``outcome`` ----------------


def _jira_cloud(outcome) -> list:
    reader = AsyncJiraCloudDocumentReader(
        base_url="https://acme.atlassian.net",
        query="q",
        email="a@b.c",
        api_token="t",
        include_attachments=True,
    )
    attachment = {"filename": "a.pdf", "content": "https://acme.atlassian.net/a"}
    issue = {"key": "E-1", "fields": {"attachment": [attachment]}}

    async def get(self, url, **kwargs):
        return _async_response(outcome)

    with (
        patch.object(reader, "_read_issues_sync", return_value=[issue]),
        patch("httpx.AsyncClient.get", get),
    ):
        return reader.read_all_documents()[0]["attachments"]


def _jira_server(outcome, response=None) -> list:
    reader = UnifiedJiraDocumentReader(
        base_url="https://jira.example.com",
        query="q",
        auth_type=JiraAuthType.SERVER_TOKEN,
        token="t",
        include_attachments=True,
    )
    attachment = {"filename": "a.pdf", "content": "https://jira.example.com/a"}
    issue = {"key": "E-1", "fields": {"attachment": [attachment]}}
    with (
        patch.object(
            reader, "_UnifiedJiraDocumentReader__read_items", return_value=[issue]
        ),
        patch(
            "requests.get",
            side_effect=lambda *a, **k: (
                response if response is not None else _sync_response(outcome)
            ),
        ),
    ):
        return reader.read_all_documents()[0]["attachments"]


_SERVER_LISTING = {
    "results": [{"title": "a.pdf", "_links": {"download": "/download/a.pdf"}}],
    "size": 1,
}


def _confluence_server(outcome, listing=None, response=None) -> list:
    reader = ConfluenceDocumentReader(
        base_url="https://c.example.com",
        query="q",
        token="t",
        include_attachments=True,
    )
    page = {"id": "7", "children": {"comment": {"size": 0}}}
    with (
        patch.object(
            reader, "_ConfluenceDocumentReader__read_items", return_value=[page]
        ),
        patch.object(
            reader,
            "_ConfluenceDocumentReader__request",
            side_effect=listing or (lambda url, params: _SERVER_LISTING),
        ),
        patch(
            "requests.get",
            side_effect=lambda *a, **k: (
                response if response is not None else _sync_response(outcome)
            ),
        ),
    ):
        return list(reader.read_all_documents())[0]["attachments"]


_CLOUD_LISTING = {"results": [{"id": "att1", "title": "a.pdf"}]}


def _confluence_cloud(outcome, listing: int = 200) -> list:
    reader = AsyncConfluenceCloudDocumentReader(
        base_url="https://acme.atlassian.net",
        query="q",
        email="a@b.c",
        api_token="t",
        include_attachments=True,
        number_of_retries=1,
    )
    page = {"content": {"id": "42"}}

    def get(*args, **kwargs):
        url = kwargs["url"]
        if url.endswith("/content/search"):
            return _v2_reply(200, {"results": []}, url)
        if url.endswith("/attachments"):
            return _v2_reply(listing, _CLOUD_LISTING, url)
        return _sync_response(outcome)

    with (
        patch.object(reader, "_read_pages_sync", return_value=[page]),
        patch("requests.get", get),
    ):
        return list(reader.read_all_documents())[0]["attachments"]


def _v2_reply(status: int, payload: dict, url: str) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.url = url
    response._content = json.dumps(payload).encode()
    return response


def _outline(outcome, listing: int = 200, size_mb: int = 10) -> list:
    reader = OutlineDocumentReader(
        base_url="https://o.example.com",
        api_token="t",
        collection_ids=["col1"],
        number_of_retries=1,
        max_attachment_size_mb=size_mb,
    )
    listed = httpx.Response(
        200,
        json={"data": [{"id": "d1"}], "pagination": {"total": 1}},
        request=httpx.Request("POST", "https://o.example.com"),
    )

    async def post(self, url, **kwargs):
        request = httpx.Request("POST", url)
        if url.endswith("documents.info"):
            return httpx.Response(200, json={"data": {"id": "d1"}}, request=request)
        data = {"data": [{"id": "att1", "name": "a.pdf"}]}
        return httpx.Response(listing, json=data, request=request)

    async def get(self, url, **kwargs):
        return _async_response(outcome)

    with (
        patch.object(reader, "_post_with_retry", return_value=listed),
        patch("httpx.AsyncClient.post", post),
        patch("httpx.AsyncClient.get", get),
    ):
        return list(reader.read_all_documents())[0]["attachments"]


_READERS = [_jira_cloud, _jira_server, _confluence_server, _confluence_cloud, _outline]


@pytest.mark.parametrize("read", _READERS)
@pytest.mark.parametrize("outcome", _RAISING)
def test_transient_download_failure(read, outcome) -> None:
    assert read(outcome) == []
    with strict_reads(), pytest.raises(IncompleteReadError, match="a.pdf|/a"):
        read(outcome)


@pytest.mark.parametrize("read", _READERS)
@pytest.mark.parametrize("outcome", _WARNING)
@pytest.mark.parametrize("strict", [False, True])
def test_lasting_download_failure_only_warns(read, outcome, strict) -> None:
    with _mode(strict):
        assert read(outcome) == []


@pytest.mark.parametrize("read", _READERS)
def test_download_succeeds_when_strict(read) -> None:
    with strict_reads():
        assert len(read(200)) == 1


def test_oversize_attachment_only_warns() -> None:
    with strict_reads():
        assert _outline(200, size_mb=0) == []


@pytest.mark.parametrize("read", [_confluence_cloud, _outline])
def test_failed_listing(read) -> None:
    assert read(200, listing=500) == []
    with strict_reads(), pytest.raises(IncompleteReadError, match="attachments"):
        read(200, listing=500)


def test_failed_server_listing_raises_when_strict() -> None:
    def listing(url, params):
        raise RuntimeError("listing gone")

    with strict_reads(), pytest.raises(IncompleteReadError, match="page 7"):
        _confluence_server(200, listing=listing)


def test_unreadable_attachment_still_only_warns_when_converting() -> None:
    from indexed.connectors.jira.unified_jira_document_converter import (
        UnifiedJiraDocumentConverter,
    )

    converter = UnifiedJiraDocumentConverter(include_attachments=True)
    attachment = {"filename": "a.pdf", "bytes": b"not a pdf"}
    with (
        strict_reads(),
        patch.object(converter._parser, "parse_bytes", side_effect=ValueError),
    ):
        assert converter._parse_attachments({"attachments": [attachment]}) == []


# --- what an error may say ------------------------------------------------------

_SIGNED = "https://cdn.example.com/a.pdf?X-Amz-Signature=SECRETSIG"


def _redirect_then_503(request: httpx.Request) -> httpx.Response:
    if request.url.host == "cdn.example.com":
        return httpx.Response(503)
    return httpx.Response(302, headers={"location": _SIGNED})


def _assert_no_signature(error: BaseException) -> None:
    assert "HTTP 503" in str(error)
    assert "SECRETSIG" not in "".join(traceback.format_exception(error))
    assert "SECRETSIG" not in str(error)


def test_redirected_download_failure_hides_the_signed_url() -> None:
    reader = OutlineDocumentReader(
        base_url="https://o.example.com", api_token="t", number_of_retries=1
    )

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_redirect_then_503), follow_redirects=True
        ) as client:
            await reader._download_attachment_url(
                client,
                asyncio.Semaphore(1),
                "https://o.example.com/api/attachments.redirect?id=att1",
                "a.pdf",
                "att1",
            )

    with strict_reads(), pytest.raises(IncompleteReadError) as error:
        asyncio.run(run())
    _assert_no_signature(error.value)


@pytest.mark.parametrize("read", [_jira_server, _confluence_server])
def test_server_download_failure_hides_the_signed_url(read) -> None:
    response = _sync_response(503)
    response.url = _SIGNED
    with strict_reads(), pytest.raises(IncompleteReadError) as error:
        read(503, response=response)
    _assert_no_signature(error.value)


def test_download_url_in_a_message_loses_its_query_and_user() -> None:
    reader = UnifiedJiraDocumentReader(
        base_url="https://jira.example.com",
        query="q",
        auth_type=JiraAuthType.SERVER_TOKEN,
        token="t",
    )
    url = "https://u:SECRETSIG@jira.example.com/a?token=SECRETSIG"
    with (
        patch("requests.get", side_effect=requests.ReadTimeout(url)),
        patch("indexed.connectors._url_guard.warn_if_off_origin", return_value=True),
        strict_reads(),
        pytest.raises(
            IncompleteReadError, match="jira.example.com/a: ReadTimeout"
        ) as error,
    ):
        reader._fetch_attachment_bytes(url)
    assert "SECRETSIG" not in "".join(traceback.format_exception(error.value))


def test_oversize_server_attachment_only_warns() -> None:
    listing = {
        "results": [
            {
                "title": "a.pdf",
                "extensions": {"fileSize": 11 * 1024 * 1024},
                "_links": {"download": "/download/a.pdf"},
            }
        ],
        "size": 1,
    }
    with strict_reads():
        assert _confluence_server(200, listing=lambda url, params: listing) == []


@pytest.mark.parametrize("read", [_confluence_cloud, _outline])
def test_forbidden_listing_raises_when_strict(read) -> None:
    with strict_reads(), pytest.raises(IncompleteReadError, match="HTTP 403"):
        read(200, listing=403)
