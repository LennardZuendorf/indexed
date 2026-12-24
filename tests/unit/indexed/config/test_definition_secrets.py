"""Where a definition applies, a secret is kept in the global ``.env`` (#476)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from indexed.config.service import ConfigService


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home, repo = tmp_path / "home", tmp_path / "repo"
    (repo / ".indexed").mkdir(parents=True)
    home.mkdir()
    (repo / "indexed.toml").write_text('version = 2\n[collections]\nuse = ["a"]\n')
    # A committed local config puts the repository in local mode.
    (repo / ".indexed" / "config.toml").write_text("")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(os, "environ", {})
    return repo


@pytest.mark.parametrize("override", [None, "local"])
def test_secret_goes_to_the_global_env_and_is_read_back(repo, override) -> None:
    service = ConfigService(workspace=repo, mode_override=override)

    service.set_value(
        "sources.jira.api_token",
        "typed-secret",
        field_info={"sensitive": True, "env_var": "ATLASSIAN_TOKEN"},
    )

    assert not (repo / ".indexed" / ".env").exists()
    assert "typed-secret" in (Path.home() / ".indexed" / ".env").read_text()
    ConfigService(workspace=repo, mode_override=override).load_raw()
    assert os.environ["ATLASSIAN_TOKEN"] == "typed-secret"


def test_without_a_definition_local_mode_keeps_its_own_env(repo) -> None:
    (repo / "indexed.toml").unlink()

    ConfigService(workspace=repo).set_value(
        "sources.jira.api_token",
        "typed-secret",
        field_info={"sensitive": True, "env_var": "ATLASSIAN_TOKEN"},
    )

    assert "typed-secret" in (repo / ".indexed" / ".env").read_text()
