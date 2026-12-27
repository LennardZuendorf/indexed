"""Only a person's own configuration turns refreshing on (R1, R2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from indexed.config import store
from indexed.core.facade_config import MCPConfig, resolve_refresh_interval


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".indexed").mkdir(parents=True)
    repo = tmp_path / "repo"
    (repo / ".indexed").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(repo)
    return home


def _global(home: Path, body: str) -> None:
    (home / ".indexed" / "config.toml").write_text(body)


def test_off_by_default(home: Path) -> None:
    assert resolve_refresh_interval({}) is None
    assert MCPConfig().refresh_enabled is False


def test_global_config_turns_it_on_hourly(home: Path) -> None:
    _global(home, "[mcp]\nrefresh_enabled = true\n")

    assert resolve_refresh_interval({}) == 3600


def test_environment_beats_global_config(home: Path) -> None:
    _global(home, "[mcp]\nrefresh_enabled = false\nrefresh_interval = '6h'\n")
    environ = {
        "INDEXED__MCP__REFRESH_ENABLED": "true",
        "INDEXED__mcp__refresh_interval": "30m",
    }

    assert resolve_refresh_interval(environ) == 1800


def test_repository_files_cannot_turn_it_on(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = Path.cwd()
    enable = "INDEXED__MCP__REFRESH_ENABLED=true\n"
    (repo / ".env").write_text(enable)
    (repo / ".indexed" / ".env").write_text(enable)
    (repo / ".indexed" / "config.toml").write_text("[mcp]\nrefresh_enabled = true\n")
    monkeypatch.delenv("INDEXED__MCP__REFRESH_ENABLED", raising=False)
    monkeypatch.setattr(store, "PROCESS_ENVIRONMENT", {})

    for mode in ("local", "global"):
        config = store.TomlStore(workspace=repo, mode_override=mode)
        raw = config.read_for_mode(mode)
    monkeypatch.delenv("INDEXED__MCP__REFRESH_ENABLED", raising=False)

    assert raw["mcp"]["refresh_enabled"] == "true", "the .env reached the usual chain"
    assert resolve_refresh_interval() is None


@pytest.mark.parametrize(
    "body",
    [
        "[mcp]\nrefresh_enabled = true\nrefresh_interval = '1m'\n",
        "[mcp]\nrefresh_enabled = 'perhaps'\n",
        "[mcp\n",
        "mcp = 3\n",
    ],
)
def test_a_setting_that_cannot_be_used_keeps_it_off(home: Path, body: str) -> None:
    _global(home, body)

    assert resolve_refresh_interval({}) is None


def test_windows_stays_off(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _global(home, "[mcp]\nrefresh_enabled = true\n")
    monkeypatch.setattr("sys.platform", "win32")

    assert resolve_refresh_interval({}) is None


def test_model_refuses_a_short_interval() -> None:
    with pytest.raises(ValueError, match="five minutes"):
        MCPConfig(refresh_interval="1m")
