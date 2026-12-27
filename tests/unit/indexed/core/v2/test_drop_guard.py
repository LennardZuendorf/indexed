"""A manifest must not name which server collection gets deleted."""

from unittest.mock import MagicMock

import pytest

from indexed.core.v2 import backends, egress
from indexed.core.v2.manifest import V2StoreRef


@pytest.mark.parametrize(
    ("name", "dropped"),
    [("production", False), ("indexed_prod", False), ("indexed_" + "a" * 32, True)],
)
def test_drop_remote_only_drops_names_indexed_creates(monkeypatch, name, dropped):
    backend = MagicMock()
    monkeypatch.setitem(backends.BACKENDS, "qdrant", backend)
    monkeypatch.setattr(egress, "authorize_store", lambda *_: None)

    backends.drop_remote("qdrant", V2StoreRef(url="http://localhost:6333", name=name))

    assert backend.drop.called is dropped
