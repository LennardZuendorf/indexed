"""Hover ownership skips store internals and other repositories' checkouts quietly."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from indexed.cli import links_wiring
from indexed.config.checkout_generations import CheckoutRepositoryError

pytestmark = pytest.mark.unit


def _store_with(tmp_path: Path) -> Path:
    store = tmp_path / "collections"
    for name in ("mine", ".indexed-locks", ".recovery", "mine.tmp-42-ab12"):
        (store / name).mkdir(parents=True)
    (store / "notes.txt").write_text("not a collection")
    return store


def test_holds_file_passes_only_collections_to_owner(tmp_path, monkeypatch):
    store = _store_with(tmp_path)
    owner = Mock(wraps=links_wiring._owner)
    log = Mock()
    monkeypatch.setattr(links_wiring, "_owner", owner)
    monkeypatch.setattr(links_wiring, "logger", log)
    uri = (tmp_path / "a.py").as_uri()

    assert links_wiring.holds_file(uri, str(store), None) is False

    passed = owner.call_args.args[1]
    assert passed == ["mine"]
    log.warning.assert_not_called()


def test_other_repositories_checkout_is_skipped_without_warning(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    file = root / "src" / "a.py"

    def source(workspace, directory):
        if directory.name == "theirs":
            raise CheckoutRepositoryError("belongs to another repository")
        return root, "src"

    log = Mock()
    monkeypatch.setattr(links_wiring, "_source", source)
    monkeypatch.setattr(links_wiring, "logger", log)

    owner = links_wiring._owner(
        file.as_uri(), ["theirs", "mine"], str(root / "store"), None
    )

    assert owner == ("mine", "src/a.py")
    log.warning.assert_not_called()
