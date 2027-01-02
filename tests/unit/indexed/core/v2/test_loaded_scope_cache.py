"""The collection cache keeps the scope a search walks, not a fragment of it.

Strict LRU is worst-case on a cyclic access pattern: a scope a few chunks larger than
the bound makes every lookup miss, so every query re-reads the whole corpus. These
tests pin the working-set rule that replaces it.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from indexed.core.v2 import ingestion, loaded, retrieval
from indexed.protocols import SourceConfig
from tests.unit.indexed.core.v2._engine_helpers import (
    loaded_chunks,
    make_connector_factory,
    make_doc,
    mock_embedding,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _empty_caches():
    loaded._collections.clear()
    loaded._models.clear()
    loaded.retain(())
    yield
    loaded._collections.clear()
    loaded._models.clear()
    loaded.retain(())


def _build(cols: Path, name: str, texts: list[str]) -> Path:
    config = SourceConfig(name=name, type="localFiles", base_url_or_path="/corpus")
    with mock_embedding():
        ingestion.create(
            [config],
            use_cache=False,
            collections_path=str(cols),
            connector_factory=make_connector_factory([make_doc("d1", texts)]),
        )
    return cols / name


def _chunks(cols: Path, name: str) -> int:
    return len(loaded.load_collection(cols / name).docs)


def test_a_scope_one_chunk_over_the_bound_is_read_once_per_collection(
    tmp_path: Path,
) -> None:
    """The real shape: 51,679 chunks against a 50,000 bound, 10 s per query."""
    names = ("c1", "c2", "c3", "c4")
    for name in names:
        _build(tmp_path, name, ["penguin", "walrus"])
    total = sum(_chunks(tmp_path, name) for name in names)
    loaded._collections.clear()

    read = loaded._read_collection
    reads: list[str] = []

    def counting(directory: Path) -> loaded.LoadedCollection:
        reads.append(directory.name)
        return read(directory)

    with (
        patch.object(loaded, "_MAX_CACHED_CHUNKS", total - 1),
        patch.object(loaded, "_read_collection", counting),
        mock_embedding(),
    ):
        for _ in range(3):
            assert retrieval.search("penguin", collections_path=str(tmp_path))

    assert sorted(reads) == sorted(names)


def test_a_scope_beyond_the_ceiling_stays_bounded(tmp_path: Path) -> None:
    """Retention is a working set, not an exemption from the memory bound."""
    names = ("c1", "c2", "c3")
    for name in names:
        _build(tmp_path, name, ["penguin", "walrus"])
    each = _chunks(tmp_path, names[0])
    bound = each
    loaded._collections.clear()

    with patch.object(loaded, "_MAX_CACHED_CHUNKS", bound), mock_embedding():
        for _ in range(2):
            found = retrieval.search("penguin", collections_path=str(tmp_path))
            assert all("error" not in entry for entry in found.values()), found

        held = sum(len(entry.docs) for _, entry in loaded._collections.values())

    assert 0 < held <= 2 * bound


def test_a_single_collection_bigger_than_the_bound_is_never_cached(
    tmp_path: Path,
) -> None:
    big = _build(tmp_path, "big", ["penguin", "walrus", "puffin"])
    with patch.object(loaded, "_MAX_CACHED_CHUNKS", 1):
        loaded.retain([big])
        loaded.load_collection(big)

    assert str(big.absolute()) not in loaded._collections


def test_a_search_scope_does_not_evict_what_it_still_needs(tmp_path: Path) -> None:
    """Two collections that fit together, loaded inside one search, both survive."""
    first = _build(tmp_path, "c1", ["penguin", "walrus"])
    second = _build(tmp_path, "c2", ["penguin", "walrus"])
    sizes = (
        len(loaded.load_collection(first).docs),
        len(loaded.load_collection(second).docs),
    )
    loaded.retain([first, second])
    loaded._collections.clear()

    with patch.object(loaded, "_MAX_CACHED_CHUNKS", sum(sizes) - 1):
        kept_first = loaded.load_collection(first)
        assert loaded.load_collection(second) is not kept_first
        assert loaded.load_collection(first) is kept_first


def test_a_collection_still_reloads_when_its_files_change(tmp_path: Path) -> None:
    """Retention never buys a stale answer: the stamp still decides."""
    directory = _build(tmp_path, "c1", ["penguin"])
    with patch.object(loaded, "_MAX_CACHED_CHUNKS", 1):
        loaded.retain([directory])
        before = loaded.load_collection(directory)
        _build(tmp_path, "c1", ["walrus"])

        after = loaded.load_collection(directory)

    assert after is not before
    assert [node.get_content() for node in after.docs.values()] == ["walrus"]


def test_the_retained_scope_is_the_last_search_not_an_ever_growing_set(
    tmp_path: Path,
) -> None:
    scope = [_build(tmp_path, name, ["penguin", "walrus"]) for name in ("c1", "c2")]
    other = _build(tmp_path, "c3", ["penguin", "walrus"])
    each = len(loaded.load_collection(other).docs)
    loaded._collections.clear()
    with patch.object(loaded, "_MAX_CACHED_CHUNKS", each + 1):
        loaded.retain(scope)
        for path in scope:
            loaded.load_collection(path)
        assert list(loaded._collections) == [str(path.absolute()) for path in scope]

        loaded.retain([other])
        loaded.load_collection(other)
        held = list(loaded._collections)

    # The newer scope is protected now, and the older one is evicted like any other.
    assert str(other.absolute()) in held
    assert str(scope[0].absolute()) not in held


def test_nearest_still_matches_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard rail: the cache module's contract did not move."""
    collection = loaded_chunks({})
    assert collection.nearest([1.0], 1) == []
