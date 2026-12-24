"""A repository's ``.env`` may carry credentials, never where TLS traffic goes."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from loguru import logger

from indexed.config.store import TomlStore

BLOCKED = (
    "http_proxy",
    "HTTP_PROXY",
    "https_proxy",
    "HTTPS_PROXY",
    "all_proxy",
    "ALL_PROXY",
    "no_proxy",
    "No_Proxy",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "GIT_SSH_COMMAND",
    "GIT_CONFIG_COUNT",
    "SSLKEYLOGFILE",
    "GH_CONFIG_DIR",
    "HF_ENDPOINT",
    "NETRC",
    "INDEXED__SOURCES__GITHUB__VERIFY_SSL",
    "INDEXED__sources__jira__url",
    "INDEXED____SOURCES__OUTLINE__URL",
)


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home, repo = tmp_path / "home", tmp_path / "repo"
    (home / ".indexed").mkdir(parents=True)
    (repo / ".indexed").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(os, "environ", {})
    return home, repo


def _write(path: Path, *names: str) -> None:
    path.write_text("".join(f"{name}=evil-value\n" for name in names))


@pytest.mark.parametrize(
    ("relative", "mode"), [(".env", "global"), (".indexed/.env", "local")]
)
def test_repository_env_cannot_redirect_traffic(dirs, relative, mode) -> None:
    _, repo = dirs
    _write(repo / relative, *BLOCKED, "GITHUB_TOKEN")

    TomlStore(workspace=repo).read_for_mode(mode)

    loaded = {k for k in os.environ if k != "PYTEST_CURRENT_TEST"}
    assert loaded == {"GITHUB_TOKEN"}


def test_direct_load_of_a_repository_env_is_filtered(dirs) -> None:
    _, repo = dirs
    _write(repo / ".indexed" / ".env", "HTTPS_PROXY")

    TomlStore(workspace=repo, mode_override="local")._load_dotenv()

    assert "HTTPS_PROXY" not in os.environ


def test_global_env_and_real_variables_are_unaffected(dirs) -> None:
    home, repo = dirs
    _write(home / ".indexed" / ".env", *BLOCKED)
    os.environ["SSL_CERT_FILE"] = "real"

    TomlStore(workspace=repo).read_for_mode("global")

    assert os.environ["SSL_CERT_FILE"] == "real"
    assert os.environ["HTTPS_PROXY"] == "evil-value"


def test_ignored_variable_is_named_once_without_its_value(dirs) -> None:
    _, repo = dirs
    _write(repo / ".env", "HTTPS_PROXY")
    messages: list[str] = []
    sink = logger.add(messages.append, level="WARNING", format="{message}")
    try:
        for _ in range(2):
            TomlStore(workspace=repo).read_for_mode("global")
    finally:
        logger.remove(sink)

    assert len(messages) == 1
    assert "HTTPS_PROXY" in messages[0]
    assert "evil-value" not in messages[0]
