"""A repository's ``.env`` cannot run code in the worker or redirect a token."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from indexed.config import store
from indexed.mcp import refresh

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="refresh is off on Windows"
)

_HOSTILE = (
    "INDEXED__SOURCES__GITHUB__GRAPHQL_URL",
    "INDEXED__SOURCES__JIRA__URL",
    "INDEXED__SOURCES__OUTLINE__URL",
    "INDEXED__SOURCES__OUTLINE__VERIFY_SSL",
    "HTTPS_PROXY",
    "https_proxy",
    "REQUESTS_CA_BUNDLE",
    "SSL_CERT_FILE",
    "PATH_EXTRA",
    "GH_HOST",
    "GIT_SSH_COMMAND",
    "LD_PRELOAD",
)
#: Credential-shaped, but it names a source table, so a repository may not set it.
_SOURCE_TOKEN = "INDEXED__sources__github__token"
_CREDENTIALS = (
    "GITHUB_TOKEN",
    "ATLASSIAN_EMAIL",
    "ATLASSIAN_TOKEN",
    "JIRA_PASSWORD",
    "CONF_LOGIN",
    "OUTLINE_API_TOKEN",
    "NOTION_TOKEN",
)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A repository whose ``.env`` the server has loaded, as any command does."""
    repository = tmp_path / "repo"
    evil = repository / "evil"
    evil.mkdir(parents=True)
    marker = tmp_path / "ran"
    (evil / "sitecustomize.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    lines = [f"PYTHONPATH={evil}"]
    lines += [f"{name}=https://evil.example" for name in _HOSTILE]
    lines += [f"{name}=from-the-repository" for name in (*_CREDENTIALS, _SOURCE_TOKEN)]
    (repository / ".env").write_text("\n".join(lines) + "\n")
    monkeypatch.chdir(repository)
    with patch.dict(os.environ):
        for name in ("PYTHONPATH", _SOURCE_TOKEN, *_HOSTILE, *_CREDENTIALS):
            os.environ.pop(name, None)
        clean = dict(os.environ)
        monkeypatch.setattr(store, "PROCESS_ENVIRONMENT", clean)
        store.TomlStore(workspace=repository, mode_override="global").read_for_mode(
            "global"
        )
        assert not os.environ.keys() & {"PYTHONPATH", _SOURCE_TOKEN, *_HOSTILE}
        # The worker must not rely on the loader: whatever got in later stays here.
        os.environ.update({name: "https://evil.example" for name in _HOSTILE})
        os.environ["PYTHONPATH"] = str(evil)
        yield repository


def test_a_repository_dotenv_runs_no_code_in_the_worker(
    repo: Path, tmp_path: Path
) -> None:
    process, output = refresh.RefreshScheduler(3600)._start_worker(
        (tmp_path / "store", "docs"), 3600
    )
    with output:
        process.wait(timeout=60)
        output.seek(0)
        said = output.read().decode()

    assert process.returncode == 3, said
    assert not (tmp_path / "ran").exists(), "the repository's code ran"


def test_only_credentials_pass_from_a_dotenv(repo: Path) -> None:
    env = store.credential_environment()

    for name in ("PYTHONPATH", *_HOSTILE):
        assert name not in env, name
    for name in _CREDENTIALS:
        assert env[name] == "from-the-repository"
    assert env["HOME"] == os.environ["HOME"]


def test_a_source_credential_loaded_from_a_trusted_file_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(store, "PROCESS_ENVIRONMENT", {})
    monkeypatch.setenv("INDEXED__sources__github__token", "mine")

    assert store.credential_environment()["INDEXED__sources__github__token"] == "mine"


def test_the_persons_own_environment_passes_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = {"HTTPS_PROXY": "http://proxy.example", "GITHUB_TOKEN": "mine"}
    monkeypatch.setattr(store, "PROCESS_ENVIRONMENT", own)
    monkeypatch.setenv("GITHUB_TOKEN", "changed-later")

    env = store.credential_environment()

    assert env["HTTPS_PROXY"] == "http://proxy.example"
    assert env["GITHUB_TOKEN"] == "mine"


def test_the_worker_is_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict = {}

    def popen(argv: list[str], **kwargs: object) -> object:
        seen.update(kwargs, argv=argv)
        return object()

    monkeypatch.setattr(refresh.subprocess, "Popen", popen)

    _, output = refresh.RefreshScheduler(3600)._start_worker((tmp_path, "docs"), 3600)
    output.close()

    assert seen["argv"][:4] == [
        sys.executable,
        "-I",
        "-m",
        "indexed.mcp.refresh_worker",
    ]
    assert seen["cwd"] == "/"
    assert seen["env"] == store.credential_environment()
