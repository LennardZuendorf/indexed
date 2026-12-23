"""The facade requires its connector wiring at the call boundary."""

import pytest

from indexed.core import engine


def test_update_requires_manifest_factory() -> None:
    with pytest.raises(TypeError, match="manifest_factory"):
        engine.update([])  # type: ignore[call-arg]


def test_create_requires_connector_factory() -> None:
    with pytest.raises(TypeError, match="connector_factory"):
        engine.create([])  # type: ignore[call-arg]
