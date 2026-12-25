"""Credentials never reach the terminal or a log."""

from __future__ import annotations

import pytest
from loguru import logger
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.utils import masking
from indexed.config.commands._helpers import _is_sensitive_key
from indexed.utils.retry import execute_with_retry

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("home")]


@pytest.mark.parametrize(
    "name",
    [
        "apikey",
        "api_key",
        "openai_api_key",
        "access_key",
        "private_key",
        "cookie",
        "auth",
        "authorization",
        "pat",
        "github_pat",
        "passwd",
        "db_pwd",
        "credentials",
    ],
)
def test_secret_names_are_masked(name):
    assert _is_sensitive_key(f"sources.x.{name}")


@pytest.mark.parametrize(
    "key",
    [
        "core.v2.embedding.max_chunk_tokens",
        "sources.files.path",
        "sources.x.author",
        "sources.x.oauth_url",
        "sources.x.pattern",
        "sources.x.repat",
        "sources.x.cookie_jar_path",
    ],
)
def test_unrelated_keys_are_not_masked(key):
    assert not _is_sensitive_key(key)


def test_config_set_masks_credentials_in_a_url():
    args = ["config", "set", "sources.x.url", "https://u:SEKRET5@h.test", "--dry-run"]
    assert "SEKRET5" not in CliRunner().invoke(app, args).output


def test_config_get_masks_what_sits_under_a_secret_section():
    runner = CliRunner()
    runner.invoke(app, ["config", "set", "sources.x.auth.value", "SEKRET5"])
    for key in ("sources.x", "sources.x.auth"):
        result = runner.invoke(app, ["--simple-output", "config", "get", key])
        assert result.exit_code == 0, result.output
        assert "SEKRET5" not in result.output


@pytest.mark.parametrize(
    "text",
    [
        "cannot read https://u:SEKRET5@h.test/x",
        "bad token=SEKRET5SEKRET5",
        "Authorization: Bearer SEKRET5SEKRET5",
        "rejected ATATTSEKRET5SEKRET5",
    ],
)
def test_text_from_elsewhere_is_redacted(text):
    assert "SEKRET5" not in masking.clean_external(text)


def test_retry_log_hides_credentials_in_a_url():
    lines: list[str] = []
    sink = logger.add(lines.append, format="{message}")

    def fail():
        raise ConnectionError("cannot reach https://u:SEK@RET@h.test/x?token=abc123")

    try:
        with pytest.raises(ConnectionError):
            execute_with_retry(fail, "GET https://u:SEKRET@h.test", retries=2, delay=0)
    finally:
        logger.remove(sink)
    text = "".join(lines)
    assert "h.test" in text
    for secret in ("SEKRET", "SEK@RET", "RET@", "abc123"):
        assert secret not in text
