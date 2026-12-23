"""System test fixtures.

This module provides fixtures for system tests (CLI correctness, multi-module workflows).
It also handles TQDM configuration which is shared with benchmarks.
"""

import os
from pathlib import Path
from typing import Iterator

import pytest

from indexed.config import reload as reload_config

if "TQDM_DISABLE" not in os.environ:
    os.environ["TQDM_DISABLE"] = "1"


def pytest_configure(config):
    """Pytest hook to ensure TQDM_DISABLE is set before any test imports."""
    # Force set TQDM_DISABLE before any tests run
    os.environ["TQDM_DISABLE"] = "1"


@pytest.fixture
def cli_runner():
    """Provide CliRunner instance for CLI tests."""
    from typer.testing import CliRunner

    return CliRunner()


@pytest.fixture
def cli_env(temp_workspace, monkeypatch):
    """Set up environment for CLI tests."""
    monkeypatch.chdir(temp_workspace)
    monkeypatch.setenv("TQDM_DISABLE", "1")
    return {"TQDM_DISABLE": "1"}


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point global storage (``~/.indexed``) at ``tmp_path/home`` (cf. #112)."""
    # Honour an explicit cache setting; only fall back to the default location.
    real_hf_home = Path(
        os.environ.get("HF_HOME") or Path(os.environ["HOME"]) / ".cache" / "huggingface"
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HF_HOME", str(real_hf_home))
    monkeypatch.setenv(
        "SENTENCE_TRANSFORMERS_HOME",
        os.environ.get("SENTENCE_TRANSFORMERS_HOME") or str(real_hf_home / "hub"),
    )
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TQDM_DISABLE", "1")
    monkeypatch.setattr(Path, "home", lambda: home)
    reload_config()
    yield home
    reload_config()
