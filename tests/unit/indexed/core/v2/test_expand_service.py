"""v2 EXPAND path: one document's chunks read from the docstore, model-free.

v2 keeps no ``documents/<id>.json``; the docstore is the source of truth. An
expand is a read of already-indexed text, so it must not need an embedding
model — this test builds the collection with a mock embedder but calls expand
with no patching at all.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from indexed.core.engine import expand
from indexed.core.v2 import ingestion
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
