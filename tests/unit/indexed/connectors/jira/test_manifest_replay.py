"""An update takes what selects and shapes documents from the manifest, not config."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from indexed.config import ConfigService, ConfigurationError
from indexed.connectors.jira import JiraCloudConnector, JiraConnector
from indexed.protocols import Manifest

pytestmark = pytest.mark.connectors

FLAVOURS = [
    (JiraConnector, "jira", "https://jira.acme.example"),
    (JiraCloudConnector, "jiraCloud", "https://acme.atlassian.net"),
]


def _config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **values: str) -> Any:
    """A real ConfigService whose config.toml and env disagree with the manifest."""
    monkeypatch.chdir(tmp_path)
    for name in ("JIRA_TOKEN", "ATLASSIAN_EMAIL", "ATLASSIAN_TOKEN"):
        monkeypatch.setenv(name, "me@acme.example")
    monkeypatch.setenv("INDEXED__sources__jira__query", "project = ENVIRONMENT")
    local = tmp_path / ".indexed"
    local.mkdir()
    lines = "\n".join(f"{k} = {v}" for k, v in values.items())
    (local / "config.toml").write_text(f"[sources.jira]\n{lines}\n", encoding="utf-8")
    return ConfigService(workspace=tmp_path, mode_override="local")


CONFLICT = {
    "url": '"https://other.example"',
    "query": '"project = OTHER"',
    "include_attachments": "true",
    "max_attachment_size_mb": "1",
    "max_chunk_tokens": "64",
    "ocr_enabled": "false",
}


def _rebuild(cls: Any, config: Any, reader: dict[str, Any]) -> Any:
    manifest = Manifest.model_validate(
        {
            "collectionName": "c",
            "updatedTime": "2026-01-01T00:00:00+00:00",
            "lastModifiedDocumentTime": "2026-01-01T00:00:00+00:00",
            "numberOfDocuments": 1,
            "numberOfChunks": 1,
            "reader": reader,
            "indexers": [],
        }
    )
    return cls.from_manifest(manifest, config, storage_path="/unused")


@pytest.mark.parametrize("cls, kind, url", FLAVOURS)
def test_stored_settings_beat_conflicting_config(
    tmp_path, monkeypatch, cls, kind: str, url: str
) -> None:
    config = _config(tmp_path, monkeypatch, **CONFLICT)
    # What create stores for a connector built with these settings.
    auth = (
        {"token": "t"}
        if cls is JiraConnector
        else {"email": "a@b.example", "api_token": "t"}
    )
    created = cls(
        url=url,
        query="project = MINE",
        include_attachments=False,
        max_attachment_size_mb=25,
        max_chunk_tokens=256,
        ocr_enabled=True,
        **auth,
    ).reader.get_reader_details()

    run = _rebuild(cls, config, created)

    assert run.reader.get_reader_details() == created
    assert run.reader.query == "project = MINE"
    assert run.reader.base_url == url
    assert run.reader.include_attachments is False
    assert run.reader.max_attachment_size_bytes == 25 * 1024 * 1024
    assert run.converter._max_chunk_tokens == 256
    assert run.converter._ocr is True
    assert run.converter._include_attachments is False


@pytest.mark.parametrize("cls, kind, url", FLAVOURS)
def test_a_missing_attachment_setting_is_not_taken_from_config(
    tmp_path, monkeypatch, cls, kind: str, url: str
) -> None:
    config = _config(tmp_path, monkeypatch, **CONFLICT)

    run = _rebuild(
        cls, config, {"type": kind, "baseUrl": url, "query": "project = MINE"}
    )

    assert run.reader.include_attachments is False


@pytest.mark.parametrize("query", [None, ""])
@pytest.mark.parametrize("cls, kind, url", FLAVOURS)
def test_a_manifest_without_a_query_is_refused(
    tmp_path, monkeypatch, cls, kind: str, url: str, query: str | None
) -> None:
    config = _config(tmp_path, monkeypatch, **CONFLICT)

    with pytest.raises(ConfigurationError, match="missing 'query'"):
        _rebuild(cls, config, {"type": kind, "baseUrl": url, "query": query})
