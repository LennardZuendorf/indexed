from pathlib import Path

import pytest

from tests.unit.indexed.core.trail_fixtures import World


@pytest.fixture
def world(tmp_path: Path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)
