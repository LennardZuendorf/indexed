"""v2 EXPAND path: one document's chunks read from the docstore, model-free.

v2 keeps no ``documents/<id>.json``; the docstore is the source of truth. An
expand is a read of already-indexed text, so it must not need an embedding
model — this test builds the collection with a mock embedder but calls expand
with no patching at all.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from indexed.core.engine import expand
from indexed.core.v2 import ingestion
from indexed.core.v2.services import expand_document
from indexed.protocols import SourceConfig
from indexed.protocols.reference import (
    ResultReference,
    chunk_digest,
    encode_reference,
)

from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    mock_embedding,
)

pytestmark = pytest.mark.unit

CHUNKS = ["alpha one", "beta two", "gamma three", "delta four"]


def _build(cols: Path) -> None:
    with mock_embedding(embed_dim=8):
        ingestion.create(
            [SourceConfig(name="c1", type="localFiles", base_url_or_path="/corpus")],
            use_cache=False,
            connector_factory=make_connector_factory([make_doc("d1", CHUNKS)]),
            collections_path=str(cols),
        )


def _reference(chunk: int, text: str) -> str:
    return encode_reference(
        ResultReference(
            collection="c1", document_id="d1", chunk=chunk, digest=chunk_digest(text)
        )
    )


def test_expand_reads_a_v2_collection_by_chunk_number(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    _build(cols)

    payload = expand(
        _reference(2, CHUNKS[2]),
        before=1,
        after=0,
        collections_path=str(cols),
    )

    assert payload["schema"] == "indexed.expand/1"
    assert [chunk["chunk"] for chunk in payload["chunks"]] == [1, 2]
    assert [chunk["role"] for chunk in payload["chunks"]] == ["before", "match"]
    assert payload["chunks"][1]["text"] == CHUNKS[2]
    assert payload["document"]["chunk_count"] == len(CHUNKS)


def test_expand_refuses_a_stale_v2_reference(tmp_path: Path) -> None:
    from indexed.core.errors import StaleReferenceError

    cols = tmp_path / "cols"
    _build(cols)
    reference = _reference(1, "text that is not in the store")

    with pytest.raises(StaleReferenceError) as caught:
        expand(reference, collections_path=str(cols))

    assert caught.value.reason == "chunk-changed"
    assert caught.value.collection == "c1"
    assert reference in str(caught.value)


def test_expand_document_states_refreshed_at(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    _build(cols)
    manifest = json.loads((cols / "c1" / "manifest.json").read_text())

    payload = expand(_reference(1, CHUNKS[1]), collections_path=str(cols))

    assert payload["document"]["refreshed_at"] == manifest["updatedTime"]


def test_expand_document_omits_unparseable_refreshed_at(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    _build(cols)
    path = cols / "c1" / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["updatedTime"] = "last Tuesday"
    path.write_text(json.dumps(manifest))

    payload = expand(_reference(1, CHUNKS[1]), collections_path=str(cols))

    assert "refreshed_at" not in payload["document"]


def test_expand_does_not_load_the_link_graph(tmp_path: Path, monkeypatch) -> None:
    from llama_index.core.graph_stores.simple_labelled import SimplePropertyGraphStore

    def loaded(*args, **kwargs):
        raise AssertionError("the graph is not needed")

    cols = tmp_path / "cols"
    _build(cols)
    monkeypatch.setattr(SimplePropertyGraphStore, "from_persist_path", loaded)
    seen: list[str] = []
    monkeypatch.setattr(
        SimplePropertyGraphStore,
        "from_persist_dir",
        lambda *args, **kwargs: seen.append("graph"),
    )

    window = expand_document("c1", "missing", collections_path=str(cols))

    assert window is None and not seen
