"""Config tests write real config files and load secrets into the environment."""

import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _own_home_and_environment(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """A later test must not meet this one's ``[sources]`` or tokens."""
    home = tmp_path_factory.mktemp("config_home")
    monkeypatch.setattr(Path, "home", lambda: home)
    with patch.dict(os.environ):
        yield
