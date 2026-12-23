"""The process-lifetime search cache: reused while files stand still, never stale."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np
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
    yield
    loaded._collections.clear()
    loaded._models.clear()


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


def test_an_unchanged_collection_is_read_once(tmp_path: Path) -> None:
    directory = _build(tmp_path, "c1", ["penguin"])

    assert loaded.load_collection(directory) is loaded.load_collection(directory)


def test_a_rebuilt_collection_is_never_served_stale(tmp_path: Path) -> None:
    directory = _build(tmp_path, "c1", ["penguin"])
    before = loaded.load_collection(directory)
    _build(tmp_path, "c1", ["walrus"])

    after = loaded.load_collection(directory)

    assert after is not before
    assert [node.get_content() for node in after.docs.values()] == ["walrus"]


@pytest.mark.parametrize(
    "file",
    ["manifest.json", "storage/docstore.json", "storage/default__vector_store.json"],
)
def test_replacing_any_file_a_search_reads_reloads(tmp_path: Path, file: str) -> None:
    """Same bytes and mtime, new inode: an atomic swap inside one clock tick."""
    import os

    directory = _build(tmp_path, "c1", ["penguin"])
    before = loaded.load_collection(directory)
    target = directory / file
    stat = target.stat()
    swapped = target.with_suffix(".new")
    swapped.write_bytes(target.read_bytes())
    os.utime(swapped, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    os.replace(swapped, target)

    assert loaded.load_collection(directory) is not before


def test_a_load_that_raced_a_rewrite_is_not_cached(tmp_path: Path) -> None:
    directory = _build(tmp_path, "c1", ["penguin"])
    read = loaded._read_collection

    def rewritten_meanwhile(path: Path) -> loaded.LoadedCollection:
        result = read(path)
        manifest = path / "manifest.json"
        manifest.write_text(manifest.read_text() + "\n")
        return result

    with patch.object(loaded, "_read_collection", rewritten_meanwhile):
        loaded.load_collection(directory)

    assert not loaded._collections


def test_the_cache_is_bounded_by_chunks_oldest_out(tmp_path: Path) -> None:
    first, second = (_build(tmp_path, name, ["one", "two"]) for name in ("c1", "c2"))
    with patch.object(loaded, "_MAX_CACHED_CHUNKS", 3):
        loaded.load_collection(first)
        loaded.load_collection(second)

    assert list(loaded._collections) == [str(second.absolute())]


def test_an_oversized_collection_leaves_the_others_cached(tmp_path: Path) -> None:
    small = _build(tmp_path, "small", ["one"])
    large = _build(tmp_path, "large", ["one", "two", "three"])
    with patch.object(loaded, "_MAX_CACHED_CHUNKS", 2):
        kept = loaded.load_collection(small)
        assert len(loaded.load_collection(large).docs) == 3

        assert list(loaded._collections) == [str(small.absolute())]
        assert loaded.load_collection(small) is kept


def test_a_collection_that_outgrew_the_cache_drops_its_stale_entry(
    tmp_path: Path,
) -> None:
    other = _build(tmp_path, "other", ["one"])
    grown = _build(tmp_path, "grown", ["one"])
    with patch.object(loaded, "_MAX_CACHED_CHUNKS", 2):
        loaded.load_collection(grown)
        loaded.load_collection(other)
        _build(tmp_path, "grown", ["one", "two", "three"])
        loaded.load_collection(grown)

    assert list(loaded._collections) == [str(other.absolute())]


def test_a_missing_collection_still_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        loaded.load_collection(tmp_path / "absent")


def test_embed_models_are_kept_per_builder_and_bounded() -> None:
    with mock_embedding():
        first = loaded.load_embed_model("a")
        assert loaded.load_embed_model("a") is first
        loaded.load_embed_model("b")
        last = loaded.load_embed_model("c")
        assert len(loaded._models) == loaded._MAX_CACHED_MODELS
    with mock_embedding():
        assert loaded.load_embed_model("c") is not last


def test_concurrent_searches_agree(tmp_path: Path) -> None:
    _build(tmp_path, "c1", ["penguin migration", "walrus nap"])

    def ask(_: int) -> str:
        return json.dumps(
            retrieval.search("penguin", collections_path=str(tmp_path)), sort_keys=True
        )

    with mock_embedding(), ThreadPoolExecutor(8) as pool:
        assert len(set(pool.map(ask, range(24)))) == 1


def test_the_query_is_embedded_once_per_search(tmp_path: Path) -> None:
    from llama_index.core.embeddings import MockEmbedding

    asked: list[str] = []

    class _Counting(MockEmbedding):
        def _get_query_embedding(self, query: str) -> list[float]:
            asked.append(query)
            return super()._get_query_embedding(query)

    for name in ("c1", "c2", "c3"):
        _build(tmp_path, name, ["penguin"])
    with patch(
        "indexed.core.v2.embedding.local.build_embed_model",
        return_value=_Counting(embed_dim=8),
    ):
        results = retrieval.search("penguin", collections_path=str(tmp_path))

    assert asked == ["penguin"]
    assert all(entry["results"] for entry in results.values())


def test_nearest_matches_the_store_it_replaced() -> None:
    """Same cosine and order as LlamaIndex's per-row loop."""
    from llama_index.core.indices.query.embedding_utils import get_top_k_embeddings

    rng = np.random.default_rng(0)
    vectors = rng.normal(size=(50, 16)).astype(np.float32)
    query = rng.normal(size=16).tolist()
    ids = [f"n{row:02d}" for row in range(50)]
    collection = loaded_chunks({})
    collection.node_ids, collection.vectors = ids, vectors
    collection.norms = np.linalg.norm(vectors.astype(np.float64), axis=1)

    scores, expected = get_top_k_embeddings(
        query,
        vectors.astype(np.float64).tolist(),
        similarity_top_k=7,
        embedding_ids=ids,
    )
    ranked = collection.nearest(query, 7)

    assert [node_id for node_id, _ in ranked] == expected
    assert [score for _, score in ranked] == pytest.approx(scores, abs=1e-12)


def test_duplicate_and_zero_vectors_order_by_id() -> None:
    row = np.random.default_rng(1).normal(size=37).astype(np.float32)
    collection = loaded_chunks({})
    collection.node_ids = [f"n{index}" for index in (4, 2, 0, 3, 1)]
    collection.vectors = np.stack([row, row, row, row, np.zeros_like(row)])
    collection.norms = np.linalg.norm(collection.vectors.astype(np.float64), axis=1)

    ranked = collection.nearest(row.tolist(), 5)

    assert [node_id for node_id, _ in ranked] == ["n0", "n2", "n3", "n4", "n1"]
    assert len({score for _, score in ranked[:4]}) == 1
    assert ranked[-1][1] == 0.0
