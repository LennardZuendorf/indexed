"""Acceptance gaps of the `indexed.cli/1` envelope: masking and error codes."""

from __future__ import annotations

import json

import httpx
import pytest
import requests
from typer.testing import CliRunner

from indexed.cli import output
from indexed.cli.app import app
from indexed.cli.utils import simple_output
from indexed.connectors.jira.async_jira_cloud_reader import JiraCloudAPIError
from indexed.core.errors import CoreV2Error

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("home")]


@pytest.fixture
def store(home, seed_v2_collection, stub_v2_embedding):
    """One readable collection and one with a corrupt manifest."""
    collections = home / ".indexed" / "data" / "collections"
    for name in ("good", "bad"):
        seed_v2_collection(
            collections,
            name,
            documents=[{"id": "a.md", "chunks": [{"indexedData": "penguin"}]}],
        )
    (collections / "bad" / "manifest.json").write_text("{garbage", encoding="utf-8")
    return collections


def _run(*args):
    result = CliRunner().invoke(app, ["--log-level", "ERROR", *args])
    simple_output.reset_simple_output()
    return result


def _envelope(*args):
    return json.loads(_run("--output", "json", *args).stdout)


def _wrapped(cause: Exception) -> CoreV2Error:
    try:
        raise CoreV2Error(f"v2 create failed: {cause}") from cause
    except CoreV2Error as exc:
        return exc


@pytest.mark.parametrize(
    "cause",
    [
        requests.exceptions.ConnectionError(
            "HTTPConnectionPool(host='h.test'): Max retries (Caused by NewConnectionError)",
            request=requests.Request("GET", "http://u:SEKRET@h.test/x?t=1").prepare(),
        ),
        httpx.ConnectError(
            "refused", request=httpx.Request("GET", "https://h.test/x?t=1")
        ),
        JiraCloudAPIError(404, "Unknown error", "https://h.test/rest?jql=a"),
    ],
)
def test_an_unreachable_source_is_source_failed(cause):
    for exc in (cause, _wrapped(cause)):
        code, message, _ = output.classify(exc)
        assert code == "source_failed"
        assert "h.test" in message
        assert len(message) <= 200
        for noise in ("SEKRET", "HTTPConnectionPool", "Max retries", "?"):
            assert noise not in message


def test_a_local_os_error_stays_a_storage_error():
    assert output.classify(_wrapped(PermissionError("denied")))[0] != "source_failed"
    assert output.classify(PermissionError("denied"))[0] == "storage_error"


@pytest.mark.parametrize(
    "args", [("index", "remove", "bad", "--force"), ("index", "update", "bad")]
)
def test_a_corrupt_collection_is_unavailable(store, args):
    document = _envelope(*args)

    assert document["exit_code"] == 1
    assert [e["code"] for e in document["errors"]] == ["collection_unavailable"]
    assert (store / "bad").is_dir()


@pytest.mark.parametrize("args", [("index", "inspect"), ("index", "search", "penguin")])
def test_a_dropped_collection_is_a_warning(store, args):
    document = _envelope(*args)

    assert document["ok"] is True, document["errors"]
    (warning,) = [
        w for w in document["warnings"] if w["code"] == "collection_unavailable"
    ]
    assert "'bad'" in warning["message"]
    for plain in ((), ("--simple-output",)):
        result = _run(*plain, *args)
        assert result.exit_code == 0
        assert "bad" not in result.stdout
