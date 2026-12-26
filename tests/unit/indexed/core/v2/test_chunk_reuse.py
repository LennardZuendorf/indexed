"""A re-chunked document keeps the vectors of chunks whose embedded text is unchanged.

The embedding here depends on its input (a hashed bag of words), so a vector
reused for the wrong text changes both the stored vectors and the search ranking.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from indexed.core.v2 import ingestion, retrieval
from indexed.protocols import SourceConfig

from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    make_update_manifest_factory,
)

CFG = SourceConfig(name="c1", type="localFiles", base_url_or_path="/corpus")
FIVE = [
    "alpha apples",
    "bravo bananas",
    "charlie cherries",
    "delta dates",
    "echo figs",
]


def _vector(text: str) -> list[float]:
    vector = [0.0] * 64
    for word in text.split():
        vector[hashlib.sha256(word.encode()).digest()[0] % 64] += 1.0
    length = sum(v * v for v in vector) ** 0.5 or 1.0
    return [v / length for v in vector]


@contextmanager
def _embedding() -> Iterator[list[str]]:
    """Yield the list of chunk texts that get embedded."""
    from llama_index.core.embeddings import MockEmbedding

    embedded: list[str] = []

    class _Hashed(MockEmbedding):
        def _get_text_embedding(self, text: str) -> list[float]:
            embedded.append(text)
            return _vector(text)

        def _get_query_embedding(self, query: str) -> list[float]:
            return _vector(query)

    with patch(
        "indexed.core.v2.embedding.local.build_embed_model",
        return_value=_Hashed(embed_dim=64),
    ):
        yield embedded


def _create(cols: Path, docs: list[dict]) -> None:
    with _embedding():
        ingestion.create(
            [CFG],
            connector_factory=make_connector_factory(docs),
            collections_path=str(cols),
        )


def _update(cols: Path, docs: list[dict]) -> list[str]:
    with _embedding() as embedded:
        ingestion.update(
            [CFG],
            collections_path=str(cols),
            manifest_factory=make_update_manifest_factory(docs),
        )
    return embedded


def _vector_file(cols: Path) -> Path:
    return cols / "c1" / "storage" / "default__vector_store.json"


def _vectors(cols: Path) -> dict[str, list[float]]:
    return json.loads(_vector_file(cols).read_text())["embedding_dict"]


def _search(cols: Path, query: str) -> dict:
    with _embedding():
        found = retrieval.search(
            query,
            configs=[CFG],
            collections_path=str(cols),
            include_matched_chunks=True,
            include_all_chunks=True,
        )
    # The one field that says when, not what.
    return {k: v for k, v in found["c1"].items() if k != "refreshedAt"}


def _assert_equals_rebuild(tmp_path: Path, cols: Path, docs: list[dict]) -> None:
    fresh = tmp_path / "rebuild"
    _create(fresh, docs)
    assert _vectors(cols) == _vectors(fresh)
    for query in ("charlie cherries", "bravo bananas", "golf grapes", "apples figs"):
        expected = _search(fresh, query)
        assert expected["results"], query
        assert _search(cols, query) == expected, query


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        pytest.param(
            FIVE, FIVE[:2] + ["golf grapes"] + FIVE[3:], ["golf grapes"], id="one-edit"
        ),
        pytest.param(FIVE, FIVE[::-1], [], id="reordered"),
        pytest.param(
            FIVE, ["golf grapes", *FIVE[:3]], ["golf grapes"], id="shifted-and-shrunk"
        ),
        pytest.param(
            ["alpha apples", "alpha apples", "bravo bananas"],
            ["bravo bananas", "alpha apples", "alpha apples", "alpha apples", "golf"],
            ["golf"],
            id="duplicate-texts",
        ),
    ],
)
def test_only_chunks_with_new_text_are_embedded(
    tmp_path: Path, before: list[str], after: list[str], expected: list[str]
) -> None:
    cols = tmp_path / "cols"
    _create(cols, [make_doc("d", before), make_doc("other", ["hotel honey"])])
    docs = [make_doc("d", after), make_doc("other", ["hotel honey"])]

    assert _update(cols, [docs[0]]) == expected

    _assert_equals_rebuild(tmp_path, cols, docs)


def test_vectors_are_not_shared_between_documents(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    _create(cols, [make_doc("a", ["alpha apples"])])

    assert _update(cols, [make_doc("b", ["alpha apples"])]) == ["alpha apples"]


def _set_version(cols: Path, version: str) -> None:
    manifest_path = cols / "c1" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["engine"]["indexedVersion"] = version
    manifest_path.write_text(json.dumps(manifest))


def _files_doc(path: str, contents: list[str]) -> dict:
    """A files-shaped doc: each chunk is prefixed with the path its metadata names."""
    doc = make_doc("f", [f"{path}\n{content}" for content in contents])
    for chunk in doc["chunks"]:
        chunk["metadata"] = {"file_path": path}
    return doc


def test_reuse_is_keyed_on_the_embedded_text(tmp_path: Path) -> None:
    """A new path prefix changes the stored chunk, not what gets embedded."""
    cols = tmp_path / "cols"
    _create(cols, [_files_doc("/old/f.txt", FIVE)])
    _set_version(cols, "0.3.2")  # the installed version depends on git tags
    docs = [_files_doc("/new/f.txt", FIVE)]

    assert _update(cols, docs) == []

    _assert_equals_rebuild(tmp_path, cols, docs)


def _make_old(cols: Path, version: str) -> None:
    """Rewrite as releases before 0.2.0 built it: the path was embedded too."""
    _set_version(cols, version)
    docstore = json.loads((cols / "c1" / "storage" / "docstore.json").read_text())
    stored = json.loads(_vector_file(cols).read_text())
    for node_id, node in docstore["docstore/data"].items():
        stored["embedding_dict"][node_id] = _vector(node["__data__"]["text"])
    _vector_file(cols).write_text(json.dumps(stored))


def test_an_older_collection_does_not_keep_path_embedded_vectors(
    tmp_path: Path,
) -> None:
    cols = tmp_path / "cols"
    old = _files_doc("/corpus/f.txt", FIVE)
    old["chunks"].append({"indexedData": "hotel honey"})
    _create(cols, [old])
    _make_old(cols, "0.0.11")
    new = _files_doc("/corpus/f.txt", FIVE[:4] + ["golf grapes"])
    new["chunks"].append({"indexedData": "hotel honey"})

    # Every path-prefixed chunk is embedded again; the plain one is reused.
    assert _update(cols, [new]) == FIVE[:4] + ["golf grapes"]

    _assert_equals_rebuild(tmp_path, cols, [new])
