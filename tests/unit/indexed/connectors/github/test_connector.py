import json
from unittest.mock import MagicMock

import pytest

from indexed.config import ConfigService, ConfigurationError
from indexed.connectors.github.connector import GitHubConnector
from indexed.connectors.github.schema import GitHubConfig
from indexed.connectors.github.github_document_converter import GitHubDocumentConverter
from indexed.connectors.github.github_graphql_reader import GitHubGraphQLReader
from indexed.protocols import ConnectorRun, SourceSync

pytestmark = pytest.mark.unit


def test_connector_type():
    connector = GitHubConnector(GitHubConfig(repos=["octo/hello"], token="ghp_x"))
    assert connector.connector_type == "github"


def test_reader_and_converter_exposed():
    connector = GitHubConnector(GitHubConfig(repos=["octo/hello"], token="ghp_x"))
    assert isinstance(connector.reader, GitHubGraphQLReader)
    assert isinstance(connector.converter, GitHubDocumentConverter)


def test_repr_reports_cloud_vs_enterprise():
    cloud = GitHubConnector(GitHubConfig(repos=["octo/hello"], token="ghp_x"))
    assert "Cloud" in repr(cloud)
    enterprise = GitHubConnector(
        GitHubConfig(repos=["octo/hello"], token="ghp_x", host="github.example.com")
    )
    assert "Enterprise" in repr(enterprise)


def test_requires_repos_or_project():
    with pytest.raises(Exception, match="repos.*project|project.*repos"):
        GitHubConnector(GitHubConfig(repos=[], project=None, token="ghp_x"))


def test_meta_identity():
    assert GitHubConnector.META.name == "github"
    assert GitHubConnector.META.config_class is GitHubConfig


def test_config_spec_has_expected_fields():
    spec = GitHubConnector.config_spec()
    assert set(["repos", "project", "host", "token", "state"]).issubset(spec.keys())
    assert spec["token"]["secret"] is True


def test_from_config_registers_and_binds():
    config_service = MagicMock()
    provider = MagicMock()
    provider.get.return_value = GitHubConfig(repos=["octo/hello"], token="ghp_x")
    config_service.bind.return_value = provider

    connector = GitHubConnector.from_config(config_service)

    config_service.register.assert_called_once_with(GitHubConfig, path="sources.github")
    assert connector.connector_type == "github"


def test_base_connector_protocol_conformance():
    from indexed.protocols import BaseConnector

    connector = GitHubConnector(GitHubConfig(repos=["octo/hello"], token="ghp_x"))
    assert isinstance(connector, BaseConnector)


class _FakeReaderDetails:
    def __init__(self, data: dict) -> None:
        self._data = data

    def model_dump(self, by_alias: bool = True) -> dict:
        return self._data


class _FakeManifest:
    def __init__(self, reader_data: dict, last_modified: str | None) -> None:
        self.reader = _FakeReaderDetails(reader_data)
        self.last_modified_document_time = last_modified
        self.collection_name = "gh-test"


def _config_service_stub(config: GitHubConfig) -> MagicMock:
    config_service = MagicMock()
    provider = MagicMock()
    provider.get.return_value = config
    config_service.bind.return_value = provider
    return config_service


def test_from_manifest_overlays_repos_and_builds_connector():
    manifest = _FakeManifest({"repos": ["octo/hello"], "state": "open"}, None)
    config_service = _config_service_stub(
        GitHubConfig(repos=["octo/hello"], token="ghp_x", state="open")
    )

    run = GitHubConnector.from_manifest(manifest, config_service, storage_path="/tmp/x")

    assert isinstance(run, ConnectorRun)
    config_service.set_overlay.assert_any_call("sources.github.repos", ["octo/hello"])
    config_service.set_overlay.assert_any_call("sources.github.state", "open")


def test_from_manifest_missing_repos_and_project_raises():
    manifest = _FakeManifest({"repos": [], "project": None}, None)
    config_service = _config_service_stub(GitHubConfig(repos=[], token="ghp_x"))

    with pytest.raises(ConfigurationError, match="repos.*project|project.*repos"):
        GitHubConnector.from_manifest(manifest, config_service, storage_path="/tmp/x")


def test_from_manifest_updates_by_partial_sync():
    manifest = _FakeManifest({"repos": ["octo/hello"]}, "2026-06-20T10:01:00Z")
    config_service = _config_service_stub(
        GitHubConfig(repos=["octo/hello"], token="ghp_x")
    )

    run = GitHubConnector.from_manifest(manifest, config_service, storage_path="/tmp/x")

    assert isinstance(run.sync, SourceSync)
    assert not run.deletions


def test_from_manifest_carries_endpoint_and_paging_settings():
    """A GHES/ghe.com collection must rebuild against its stored endpoint, not
    whatever `sources.github.*` happens to hold at update time."""
    manifest = _FakeManifest(
        {
            "repos": ["octo/hello"],
            "host": "github.acme.internal",
            "graphqlUrl": "https://github.acme.internal/api/graphql",
            "pageSize": 25,
            "maxConcurrentRequests": 2,
        },
        None,
    )
    config_service = _config_service_stub(
        GitHubConfig(repos=["octo/hello"], token="ghp_x", host="github.acme.internal")
    )

    GitHubConnector.from_manifest(manifest, config_service, storage_path="/tmp/x")

    calls = {c.args[0]: c.args[1] for c in config_service.set_overlay.call_args_list}
    assert calls["sources.github.host"] == "github.acme.internal"
    assert (
        calls["sources.github.graphql_url"]
        == "https://github.acme.internal/api/graphql"
    )
    assert calls["sources.github.page_size"] == 25
    assert calls["sources.github.max_concurrent_requests"] == 2


def test_reader_details_round_trip_through_optional_overlays():
    """Every reader-details key that maps to a GitHubConfig field must have an
    overlay entry — otherwise it silently reverts to the default on update."""
    from indexed.connectors.github.connector import _OPTIONAL_OVERLAYS

    connector = GitHubConnector(
        GitHubConfig(repos=["octo/hello"], token="ghp_x", host="github.acme.internal")
    )
    details = connector.reader.get_reader_details()
    overlaid = {manifest_key for manifest_key, _ in _OPTIONAL_OVERLAYS}

    assert set(details) - overlaid == {"type"}


@pytest.mark.parametrize("source", ["toml", "env", "leftover overlay"])
def test_from_manifest_settings_beat_later_config(
    source: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A filter the collection was built without must not delete its documents."""
    later = {
        "labels": ["bug"],
        "project": "acme/9",
        "state": "open",
        "include_pull_requests": True,
        "include_comments": False,
    }
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    (tmp_path / ".indexed").mkdir()
    config = ConfigService(workspace=tmp_path, mode_override="local")
    if source == "toml":
        (tmp_path / ".indexed" / "config.toml").write_text(
            "[sources.github]\n"
            'labels = ["bug"]\nproject = "acme/9"\nstate = "open"\n'
            "include_pull_requests = true\ninclude_comments = false\n"
        )
    elif source == "env":
        for key, value in later.items():
            raw = json.dumps(value) if isinstance(value, (list, bool)) else value
            monkeypatch.setenv(f"INDEXED__sources__github__{key}", raw)
    else:  # what the previous collection of the same run left behind
        for key, value in later.items():
            config.set_overlay(f"sources.github.{key}", value)
    built = GitHubConnector(GitHubConfig(repos=["octo/hello"], token="t"))
    details = built.reader.get_reader_details()
    manifest = _FakeManifest(details, None)

    run = GitHubConnector.from_manifest(manifest, config, storage_path="/tmp/x")

    assert run.reader.get_reader_details() == details
