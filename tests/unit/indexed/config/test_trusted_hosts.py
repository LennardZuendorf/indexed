"""Hosts the user let ``indexed init`` send a token to."""

from __future__ import annotations

from pathlib import Path

import pytest

from indexed.config.storage import get_global_root
from indexed.config.trusted_hosts import TrustedHosts, origin_of, parse_trust_host


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


@pytest.mark.parametrize(
    "url, origin",
    [
        ("HTTPS://Jira.Corp.example:443/rest", "https://jira.corp.example"),
        ("http://jira.corp.example:80", "http://jira.corp.example"),
        ("https://jira.corp.example:8443/", "https://jira.corp.example:8443"),
        ("http://jira.corp.example:443", "http://jira.corp.example:443"),
        ("https://[::1]:8443/x", "https://[::1]:8443"),
    ],
)
def test_origin_is_normalized(url: str, origin: str):
    assert origin_of(url) == origin


@pytest.mark.parametrize(
    "value, origin",
    [
        ("Jira.example", "https://jira.example"),
        ("jira.example:8443", "https://jira.example:8443"),
        ("http://jira.example", "http://jira.example"),
        ("https://jira.example/", "https://jira.example"),
    ],
)
def test_a_trust_host_value_names_an_origin(value: str, origin: str):
    assert parse_trust_host(value) == origin


@pytest.mark.parametrize(
    "value", ["", "a/b", "u@h", "https://h?q=1", "ftp://h", "h:0", "h:x", "a b"]
)
def test_other_values_are_refused(value: str):
    with pytest.raises(ValueError):
        parse_trust_host(value)


def test_origins_are_stored_under_the_global_root(isolated_home: Path):
    TrustedHosts().add("https://b.example")
    TrustedHosts().add("https://a.example")

    assert TrustedHosts().origins() == {"https://a.example", "https://b.example"}
    assert (get_global_root() / "trusted_hosts.json").is_file()
    assert [p.name for p in get_global_root().iterdir()] == ["trusted_hosts.json"]


@pytest.mark.parametrize("content", ["{", '{"a": 1}', "[1]", "\udcff"])
def test_a_corrupt_file_trusts_nothing(isolated_home: Path, content: str):
    path = get_global_root() / "trusted_hosts.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(content.encode("utf-8", "surrogateescape"))

    assert TrustedHosts().origins() == set()


def test_a_failed_write_leaves_the_file(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
):
    TrustedHosts().add("https://a.example")

    def broken(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("indexed.config.trusted_hosts.os.replace", broken)

    with pytest.raises(OSError):
        TrustedHosts().add("https://b.example")
    assert TrustedHosts().origins() == {"https://a.example"}
    assert [p.name for p in get_global_root().iterdir()] == ["trusted_hosts.json"]
