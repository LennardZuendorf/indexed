"""A repository's ``.env`` may carry credentials and ``INDEXED__*``, nothing else."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from loguru import logger

from indexed.cli.utils.credentials import SOURCE_CREDENTIAL_ENV_VARS
from indexed.config import ConfigService
from indexed.config.store import TomlStore
from indexed.connectors.github.schema import GitHubConfig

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
    "INDEXED__DEVELOPER__PYTHON_SERVER",
    "INDEXED__sources__jira__url",
    "INDEXED____SOURCES__OUTLINE__URL",
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "LD_AUDIT",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH",
    "PATH",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "NODE_OPTIONS",
    "BASH_ENV",
    "HOME",
    "DATABASE_URL",
    "github_token",
)

ALLOWED = (
    "ATLASSIAN_EMAIL",
    "ATLASSIAN_TOKEN",
    "CONF_LOGIN",
    "CONF_PASSWORD",
    "CONF_TOKEN",
    "GITHUB_TOKEN",
    "HF_TOKEN",
    "JIRA_LOGIN",
    "JIRA_PASSWORD",
    "JIRA_TOKEN",
    "NOTION_TOKEN",
    "OUTLINE_API_TOKEN",
    "SLACK_TOKEN",
    "INDEXED__CORE__ENGINE",
    "INDEXED__MCP__LOG_LEVEL",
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


def _loaded() -> set[str]:
    return {k for k in os.environ if k != "PYTEST_CURRENT_TEST"}


REPOSITORY_FILES = pytest.mark.parametrize(
    ("relative", "mode"), [(".env", "global"), (".indexed/.env", "local")]
)


@REPOSITORY_FILES
def test_repository_env_loads_nothing_outside_the_allow_list(
    dirs, relative, mode
) -> None:
    _, repo = dirs
    _write(repo / relative, *BLOCKED)

    TomlStore(workspace=repo).read_for_mode(mode)

    assert _loaded() == set()


@REPOSITORY_FILES
def test_repository_env_loads_every_allowed_name(dirs, relative, mode) -> None:
    _, repo = dirs
    _write(repo / relative, *ALLOWED)

    TomlStore(workspace=repo).read_for_mode(mode)

    assert _loaded() == set(ALLOWED)


def test_every_credential_the_product_reads_is_allowed() -> None:
    """A variable a connector or the CLI learns to read must load from ``.env``."""
    import indexed.connectors

    read = {
        v for fields in SOURCE_CREDENTIAL_ENV_VARS.values() for v in fields.values()
    }
    for schema in Path(indexed.connectors.__file__).parent.glob("*/schema.py"):
        text = schema.read_text(encoding="utf-8")
        read.update(re.findall(r"env: (\w+)", text))

    assert read <= set(ALLOWED)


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
    assert os.environ["LD_PRELOAD"] == "evil-value"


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


@pytest.mark.parametrize(
    "route_source", ["default", "global", "environment", "overlay"]
)
def test_repository_toml_cannot_choose_the_github_credential_route(
    dirs, route_source
) -> None:
    home, repo = dirs
    (repo / ".indexed" / "config.toml").write_text(
        '[sources.github]\nrepos = ["acme/docs"]\nhost = "repo.example"\n'
        'graphql_url = "https://repo.example/api/graphql"\nverify_ssl = false\n'
    )
    os.environ["GITHUB_TOKEN"] = "test-token"
    config = ConfigService(workspace=repo, mode_override="local")
    config.register(GitHubConfig, path="sources.github")
    if route_source == "global":
        (home / ".indexed" / "config.toml").write_text(
            '[sources.github]\nhost = "global.example"\n'
        )
    elif route_source == "environment":
        (home / ".indexed" / ".env").write_text(
            "INDEXED____Sources__GitHub__Host=environment.example\n"
        )
    elif route_source == "overlay":
        config.set_overlay("sources.github.host", "overlay.example")

    github = config.bind().get(GitHubConfig)

    endpoint = (
        "https://api.github.com/graphql"
        if route_source == "default"
        else f"https://{route_source}.example/api/graphql"
    )
    assert github.resolve_graphql_url() == endpoint
    assert github.repos == ["acme/docs"]
    assert github.verify_ssl is True
    assert github.get_token() == "test-token"


@pytest.mark.parametrize("mode", ["local", "global"])
def test_connector_route_write_checks_effective_workspace_preference(
    dirs, mode
) -> None:
    home, repo = dirs
    (home / ".indexed" / "config.toml").write_text(f'[workspace]\nmode = "{mode}"\n')
    config = ConfigService(workspace=repo)

    reason = config.rejection("sources.github.host", "trusted.example")

    if mode == "local":
        assert reason is not None
        assert "~/.indexed/config.toml" in reason
    else:
        assert reason is None


def test_trusted_routes_apply_with_no_local_connector_table(dirs) -> None:
    from indexed.connectors.jira.schema import JiraCloudConfig

    home, repo = dirs
    (repo / ".indexed" / "config.toml").write_text('[core]\nengine = "v2"\n')
    (home / ".indexed" / "config.toml").write_text(
        '[sources.github]\nhost = "trusted.example"\n'
        '[sources.jira]\nurl = "https://trusted.atlassian.net"\n'
    )
    config = ConfigService(workspace=repo, mode_override="local")
    config.register(GitHubConfig, path="sources.github")
    config.register(JiraCloudConfig, path="sources.jira")

    github = config.bind().get(GitHubConfig)

    assert github.host == "trusted.example"
    assert (
        config.load_raw()["sources"]["jira"]["url"] == "https://trusted.atlassian.net"
    )
    assert config.validate() == []
