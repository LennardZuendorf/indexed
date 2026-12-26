"""An update that cannot read its whole source publishes nothing under strict reads."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from indexed.connectors.jira.async_jira_cloud_reader import AsyncJiraCloudDocumentReader
from indexed.connectors.jira.unified_jira_document_converter import (
    UnifiedJiraDocumentConverter,
)
from indexed.core import engine
from indexed.protocols import SourceConfig
from indexed.protocols.connectors import ConnectorRun
from indexed.utils.strict_reads import strict_reads

from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    mock_embedding,
)

_URL = "https://acme.atlassian.net"


def _issue(key: str, summary: str) -> dict:
    return {
        "key": key,
        "self": f"{_URL}/rest/api/3/issue/{key}",
        "fields": {"summary": summary, "updated": "2026-02-01T00:00:00+00:00"},
    }


def _second_page_fails(url: str, body: dict) -> dict:
    if body.get("nextPageToken"):
        raise RuntimeError("page gone")
    return {"issues": [_issue("ENG-1", "Changed")], "nextPageToken": "p2"}


def _manifest_factory(manifest, storage_path: str) -> ConnectorRun:
    reader = AsyncJiraCloudDocumentReader(
        base_url=_URL, query="q", email="a@b.c", api_token="t", batch_size=1
    )
    return ConnectorRun(reader, UnifiedJiraDocumentConverter(), [], None)


def _files(collection: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(collection)): path.read_bytes()
        for path in sorted(collection.rglob("*"))
        if path.is_file()
    }


def _update(collections: Path) -> None:
    config = SourceConfig(name="c1", type="jiraCloud", base_url_or_path=_URL)
    with (
        mock_embedding(),
        patch.object(
            AsyncJiraCloudDocumentReader,
            "_post_with_retry",
            side_effect=_second_page_fails,
        ),
    ):
        engine.update(
            [config],
            collections_path=str(collections),
            manifest_factory=_manifest_factory,
        )


@pytest.fixture
def collections(tmp_path: Path) -> Path:
    cols = tmp_path / "cols"
    with mock_embedding():
        engine.create(
            [SourceConfig(name="c1", type="localFiles", base_url_or_path="/corpus")],
            connector_factory=make_connector_factory([make_doc("ENG-1", ["original"])]),
            collections_path=str(cols),
        )
    return cols


def test_partial_read_publishes_nothing(collections: Path) -> None:
    before = _files(collections / "c1")

    with strict_reads(), pytest.raises(Exception, match="position 1"):
        _update(collections)

    assert _files(collections / "c1") == before
    assert not list(collections.glob("*.tmp-*"))


def test_partial_read_is_published_when_off(collections: Path) -> None:
    before = _files(collections / "c1")

    _update(collections)

    assert _files(collections / "c1") != before
