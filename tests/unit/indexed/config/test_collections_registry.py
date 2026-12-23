"""Unit tests for reading the collection registry and pointer files (#346).

Nothing writes these files any more; the ids in them must keep resolving.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from indexed.config.collections_registry import (
    CollectionRecord,
    CollectionRegistry,
    CollectionRegistryError,
    WorkspacePointers,
)
from tests.conftest import write_registry


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))


def test_records_resolve_by_id_and_by_name(tmp_path: Path) -> None:
    ids = write_registry(tmp_path, "docs", "code")
    registry = CollectionRegistry(tmp_path)

    code = CollectionRecord(id=ids["code"], name="code")
    assert registry.by_id(ids["code"]) == registry.find("code") == code
    assert registry.by_id("f" * 32) is None
    assert registry.find("other") is None


def test_no_registry_means_no_records(tmp_path: Path) -> None:
    assert CollectionRegistry(tmp_path).records() == []


def test_unknown_fields_are_ignored(tmp_path: Path) -> None:
    registry = CollectionRegistry(tmp_path)
    entry = {"id": "a" * 32, "name": "docs", "added_later": {"nested": True}}
    _write(registry.path, {"version": "1", "extra": 1, "collections": [entry]})

    assert registry.records() == [CollectionRecord(id="a" * 32, name="docs")]


def test_a_renamed_collection_is_named_by_its_directory(tmp_path: Path) -> None:
    """Older releases kept the old name in the record of a renamed collection."""
    registry = CollectionRegistry(tmp_path)
    entries = [
        {"id": "a" * 32, "name": "docs", "path": "collections/docs-331d79d7"},
        {"id": "b" * 32, "name": "docs", "path": "collections/docs"},
        {"id": "c" * 32, "name": "code"},
    ]
    _write(registry.path, {"version": "1", "collections": entries})
    before = registry.path.read_bytes()

    renamed, docs, code = registry.records()

    assert [renamed.name, docs.name, code.name] == ["docs-331d79d7", "docs", "code"]
    assert registry.by_id("a" * 32) == registry.find("docs-331d79d7") == renamed
    assert registry.by_id("b" * 32) == registry.find("docs") == docs
    assert registry.path.read_bytes() == before


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"version": "9", "collections": []}, "version"),
        ([], "JSON object"),
        ({"version": "1"}, "must be a list"),
        ({"version": "1", "collections": [{"id": "a"}]}, "'name'"),
        (
            {
                "version": "1",
                "collections": [{"id": "a", "name": "x"}, {"id": "a", "name": "y"}],
            },
            "duplicate",
        ),
    ],
)
def test_an_untrusted_registry_fails_loud(
    tmp_path: Path, payload: object, message: str
) -> None:
    registry = CollectionRegistry(tmp_path)
    _write(registry.path, payload)
    with pytest.raises(CollectionRegistryError, match=message):
        registry.records()


def test_unreadable_registry_fails_loud(tmp_path: Path) -> None:
    registry = CollectionRegistry(tmp_path)
    registry.path.parent.mkdir(parents=True)
    registry.path.write_text("{not json")
    with pytest.raises(CollectionRegistryError, match="Cannot read"):
        registry.records()


def test_pointer_names_the_shared_root_while_it_exists(tmp_path: Path) -> None:
    """A stale pointer must not brick every command in the workspace."""
    shared = tmp_path / "store"
    shared.mkdir()
    pointers = WorkspacePointers(tmp_path / "proj")
    assert pointers.shared_root() is None

    _write(
        pointers.path,
        {
            "version": "1",
            "collections_root": str(shared),
            "collections": {"docs": "a" * 32},
        },
    )
    assert pointers.shared_root() == shared

    shared.rmdir()
    assert pointers.shared_root() is None
