"""Tests for Confluence reader attachment fetching."""

from unittest.mock import MagicMock, patch

import pytest

from indexed.connectors.confluence.confluence_document_reader import (
    ConfluenceDocumentReader,
)
from indexed.connectors.confluence.async_confluence_cloud_reader import (
    AsyncConfluenceCloudDocumentReader,
)

pytestmark = pytest.mark.connectors


# ---------------------------------------------------------------------------
# Confluence Server/DC reader
# ---------------------------------------------------------------------------


class TestConfluenceDocumentReaderAttachments:
    """Test attachment fetching in ConfluenceDocumentReader."""

    def _make_reader(self, include_attachments=True, max_mb=10):
        return ConfluenceDocumentReader(
            base_url="https://confluence.example.com",
            query="space = DEV",
            token="test-token",
            include_attachments=include_attachments,
            max_attachment_size_mb=max_mb,
        )

    def test_read_all_documents_includes_attachments(self):
        """When include_attachments=True, doc dict has 'attachments' key."""
        reader = self._make_reader(include_attachments=True)

        page = {
            "id": "123",
            "title": "Test",
            "children": {"comment": {"size": 0}},
        }

        att_api_response = {
            "results": [
                {
                    "title": "doc.pdf",
                    "extensions": {"fileSize": 1024},
                    "_links": {"download": "/download/attachments/123/doc.pdf"},
                    "metadata": {"mediaType": "application/pdf"},
                },
            ],
            "size": 1,
        }

        # Mock __read_items to yield one page
        with (
            patch.object(
                reader, "_ConfluenceDocumentReader__read_items", return_value=[page]
            ),
            patch.object(
                reader, "_ConfluenceDocumentReader__read_comments", return_value=[]
            ),
            patch.object(
                reader,
                "_ConfluenceDocumentReader__request",
                return_value=att_api_response,
            ),
            patch.object(
                reader,
                "_ConfluenceDocumentReader__fetch_attachment_bytes",
                return_value=b"pdf content",
            ),
        ):
            docs = list(reader.read_all_documents())

        assert len(docs) == 1
        assert "attachments" in docs[0]
        assert len(docs[0]["attachments"]) == 1
        assert docs[0]["attachments"][0]["filename"] == "doc.pdf"
        assert docs[0]["attachments"][0]["bytes"] == b"pdf content"

    def test_read_all_documents_no_attachments_when_disabled(self):
        """When include_attachments=False, doc dict has no 'attachments' key."""
        reader = self._make_reader(include_attachments=False)

        page = {
            "id": "123",
            "title": "Test",
            "children": {"comment": {"size": 0}},
        }

        with (
            patch.object(
                reader, "_ConfluenceDocumentReader__read_items", return_value=[page]
            ),
            patch.object(
                reader, "_ConfluenceDocumentReader__read_comments", return_value=[]
            ),
        ):
            docs = list(reader.read_all_documents())

        assert len(docs) == 1
        assert "attachments" not in docs[0]

    def test_oversized_attachments_skipped(self):
        """Attachments exceeding size limit are skipped."""
        reader = self._make_reader(include_attachments=True, max_mb=1)

        page = {"id": "123", "title": "Test", "children": {"comment": {"size": 0}}}

        att_api_response = {
            "results": [
                {
                    "title": "huge.zip",
                    "extensions": {"fileSize": 50_000_000},  # 50MB
                    "_links": {"download": "/download/attachments/123/huge.zip"},
                    "metadata": {},
                },
            ],
            "size": 1,
        }

        with (
            patch.object(
                reader, "_ConfluenceDocumentReader__read_items", return_value=[page]
            ),
            patch.object(
                reader, "_ConfluenceDocumentReader__read_comments", return_value=[]
            ),
            patch.object(
                reader,
                "_ConfluenceDocumentReader__request",
                return_value=att_api_response,
            ),
        ):
            docs = list(reader.read_all_documents())

        assert docs[0]["attachments"] == []

    def test_attachment_no_download_link_skipped(self):
        """Attachments without download link are skipped."""
        reader = self._make_reader(include_attachments=True)

        page = {"id": "123", "title": "Test", "children": {"comment": {"size": 0}}}

        att_api_response = {
            "results": [
                {
                    "title": "no_link.pdf",
                    "extensions": {"fileSize": 100},
                    "_links": {},  # no download
                    "metadata": {},
                },
            ],
            "size": 1,
        }

        with (
            patch.object(
                reader, "_ConfluenceDocumentReader__read_items", return_value=[page]
            ),
            patch.object(
                reader, "_ConfluenceDocumentReader__read_comments", return_value=[]
            ),
            patch.object(
                reader,
                "_ConfluenceDocumentReader__request",
                return_value=att_api_response,
            ),
        ):
            docs = list(reader.read_all_documents())

        assert docs[0]["attachments"] == []

    def test_attachment_download_failure_skipped(self):
        """Failed attachment download is skipped gracefully."""
        reader = self._make_reader(include_attachments=True)

        page = {"id": "123", "title": "Test", "children": {"comment": {"size": 0}}}

        att_api_response = {
            "results": [
                {
                    "title": "fail.pdf",
                    "extensions": {"fileSize": 100},
                    "_links": {"download": "/download/fail.pdf"},
                    "metadata": {},
                },
            ],
            "size": 1,
        }

        with (
            patch.object(
                reader, "_ConfluenceDocumentReader__read_items", return_value=[page]
            ),
            patch.object(
                reader, "_ConfluenceDocumentReader__read_comments", return_value=[]
            ),
            patch.object(
                reader,
                "_ConfluenceDocumentReader__request",
                return_value=att_api_response,
            ),
            patch.object(
                reader,
                "_ConfluenceDocumentReader__fetch_attachment_bytes",
                return_value=None,
            ),
        ):
            docs = list(reader.read_all_documents())

        assert docs[0]["attachments"] == []

    def test_fetch_attachment_bytes_success(self):
        """Test successful attachment byte download."""
        reader = self._make_reader()

        mock_resp = MagicMock()
        mock_resp.content = b"file bytes"
        mock_resp.raise_for_status = MagicMock()

        with patch(
            "indexed.connectors.confluence.confluence_document_reader.requests.get",
            return_value=mock_resp,
        ):
            result = reader._ConfluenceDocumentReader__fetch_attachment_bytes(
                "https://confluence.example.com/download/test.pdf"
            )

        assert result == b"file bytes"

    def test_fetch_attachment_bytes_failure(self):
        """Test failed download returns None."""
        reader = self._make_reader()

        with patch(
            "indexed.connectors.confluence.confluence_document_reader.requests.get",
            side_effect=ConnectionError("fail"),
        ):
            result = reader._ConfluenceDocumentReader__fetch_attachment_bytes(
                "https://confluence.example.com/download/fail.pdf"
            )

        assert result is None

    def test_off_origin_attachment_skipped(self):
        """Off-origin attachment URL: no HTTP request made, returns None."""
        reader = self._make_reader(include_attachments=True)

        with patch(
            "indexed.connectors.confluence.confluence_document_reader.requests.get"
        ) as mock_get:
            result = reader._ConfluenceDocumentReader__fetch_attachment_bytes(
                "https://evil.attacker.test/steal"
            )

        mock_get.assert_not_called()
        assert result is None

    def test_same_origin_attachment_downloads(self):
        """Same-origin attachment URL: download proceeds (regression)."""
        reader = self._make_reader(include_attachments=True)

        mock_resp = MagicMock()
        mock_resp.content = b"pdf bytes"
        mock_resp.raise_for_status = MagicMock()

        with patch(
            "indexed.connectors.confluence.confluence_document_reader.requests.get",
            return_value=mock_resp,
        ) as mock_get:
            result = reader._ConfluenceDocumentReader__fetch_attachment_bytes(
                "https://confluence.example.com/secure/attachment/123/file.pdf"
            )

        mock_get.assert_called_once()
        assert result == b"pdf bytes"


# ---------------------------------------------------------------------------
# Confluence Cloud reader (REST v2 attachments)
# ---------------------------------------------------------------------------


def _cloud_reader(include_attachments=True, max_mb=10):
    return AsyncConfluenceCloudDocumentReader(
        base_url="https://company.atlassian.net",
        query="space = DEV",
        email="user@example.com",
        api_token="tok",
        include_attachments=include_attachments,
        max_attachment_size_mb=max_mb,
        number_of_retries=1,
    )


def _v2(title="good.pdf", size=100, link="/download/good.pdf"):
    return {
        "id": "att1",
        "title": title,
        "fileSize": size,
        "mediaType": "application/pdf",
        "version": {"number": 3},
        "downloadLink": link,
    }


def _download(status=200, content=b"pdf data"):
    response = MagicMock(status_code=status, ok=status < 400, content=content)
    return patch("requests.get", return_value=response)


class TestCloudReaderAttachments:
    def test_list_attachments_follows_the_next_link(self):
        reader = _cloud_reader()
        next_link = "/wiki/api/v2/pages/1/attachments?cursor=b"
        pages = [
            {"results": [_v2("a")], "_links": {"next": next_link}},
            {"results": [_v2("b")]},
        ]

        with patch.object(reader, "get_json", side_effect=pages) as get:
            listed = reader.list_attachments("1")

        assert [a["title"] for a in listed] == ["a", "b"]
        assert listed[0]["version"] == 3
        assert listed[0]["download"] == (
            "/rest/api/content/1/child/attachment/att1/download"
        )
        assert get.call_args.args == (
            "https://company.atlassian.net/wiki/api/v2/pages/1/attachments?cursor=b",
            None,
        )

    def test_download_uses_the_wiki_path_and_follows_redirects(self):
        reader = _cloud_reader()

        with _download() as get:
            got = reader.download_attachment({**_attachment(), "size": 1})

        assert got == {
            "filename": "good.pdf",
            "bytes": b"pdf data",
            "mimeType": "application/pdf",
        }
        assert get.call_args.kwargs["url"] == (
            "https://company.atlassian.net/wiki/download/good.pdf"
        )
        assert "allow_redirects" not in get.call_args.kwargs

    @pytest.mark.parametrize(
        "change",
        [{"size": 50_000_000}, {"download": ""}],
        ids=["oversized", "no link"],
    )
    def test_skipped_without_a_request(self, change):
        reader = _cloud_reader()

        with _download() as get:
            assert reader.download_attachment({**_attachment(), **change}) is None

        get.assert_not_called()

    def test_http_error_is_skipped(self):
        with _download(status=404):
            assert _cloud_reader().download_attachment(_attachment()) is None

    def test_network_error_is_skipped(self):
        with patch("requests.get", side_effect=ConnectionError("down")):
            assert _cloud_reader().download_attachment(_attachment()) is None

    @pytest.mark.parametrize("enabled", [True, False])
    def test_read_all_documents_adds_attachments_when_enabled(self, enabled):
        reader = _cloud_reader(include_attachments=enabled)
        page = {"content": {"id": "1"}}

        with (
            patch.object(reader, "_read_pages_sync", return_value=[page]),
            patch.object(reader, "read_comments", return_value=[]),
            patch.object(reader, "list_attachments", return_value=[_attachment()]),
            _download(),
        ):
            (doc,) = reader.read_all_documents()

        assert ("attachments" in doc) is enabled

    def test_failed_listing_leaves_the_page_without_attachments(self):
        reader = _cloud_reader()

        with (
            patch.object(
                reader, "_read_pages_sync", return_value=[{"content": {"id": "1"}}]
            ),
            patch.object(reader, "read_comments", return_value=[]),
            patch.object(reader, "list_attachments", side_effect=RuntimeError("x")),
        ):
            (doc,) = reader.read_all_documents()

        assert doc["attachments"] == []


def _attachment():
    return {
        "id": "att1",
        "title": "good.pdf",
        "version": 3,
        "size": 100,
        "mediaType": "application/pdf",
        "download": "/download/good.pdf",
    }
