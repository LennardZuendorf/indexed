"""Unit tests for the v2 ``BaseEmbedding`` wrapper over the ONNX runtime.

Model-free: the wrapper is only plumbing between LlamaIndex's embed contract and
``OnnxEmbeddingModel``, so the runtime is faked and the contract is what is
pinned (each entry point returns plain ``list[float]`` rows, and the batch entry
point passes the whole list through in one call).
"""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np
import pytest

import indexed.core.v2.embedding.onnx as onnx_module


class _FakeRuntime:
    """Records what the wrapper asked the torch-free runtime for."""

    def __init__(self) -> None:
        self.single: list[str] = []
        self.batches: list[list[str]] = []
        self.kwargs: list[dict[str, Any]] = []

    def encode(self, sentences: Any, **kwargs: Any) -> Any:
        self.kwargs.append(kwargs)
        if isinstance(sentences, str):
            self.single.append(sentences)
            return np.array([0.6, 0.8], dtype=np.float32)
        self.batches.append(list(sentences))
        return np.array([[0.6, 0.8] for _ in sentences], dtype=np.float32)


@pytest.fixture
def embed_model(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, _FakeRuntime]:
    runtime = _FakeRuntime()
    monkeypatch.setattr(onnx_module, "OnnxEmbeddingModel", lambda snapshot: runtime)
    return onnx_module.OnnxSnapshotEmbedding(
        "/tmp/snapshot", "all-MiniLM-L6-v2"
    ), runtime


def test_text_and_query_embeddings_are_plain_float_lists(embed_model) -> None:
    model, runtime = embed_model

    text_vector = model._get_text_embedding("penguin migration")
    query_vector = model._get_query_embedding("penguin migration")

    assert text_vector == [pytest.approx(0.6), pytest.approx(0.8)]
    assert query_vector == text_vector
    assert all(isinstance(value, float) for value in text_vector)
    assert runtime.single == ["penguin migration", "penguin migration"]


def test_async_query_embedding_matches_the_sync_one(embed_model) -> None:
    model, _ = embed_model

    assert asyncio.run(model._aget_query_embedding("antarctic coastline")) == (
        model._get_query_embedding("antarctic coastline")
    )


def test_batch_embedding_takes_one_pass_through_the_runtime(embed_model) -> None:
    model, runtime = embed_model

    rows = model._get_text_embeddings(["first", "second"])

    assert len(rows) == 2
    assert all(isinstance(row, list) for row in rows)
    assert runtime.batches == [["first", "second"]]


def test_model_name_and_batch_size_reach_the_embedding_contract(embed_model) -> None:
    model, _ = embed_model

    assert model.model_name == "all-MiniLM-L6-v2"
    assert model.embed_batch_size == 32


def test_every_entry_point_asks_for_normalised_vectors(embed_model) -> None:
    """v2's torch path is ``HuggingFaceEmbedding(normalize=True)``; match it."""
    model, runtime = embed_model

    model._get_text_embedding("first")
    model._get_text_embeddings(["second", "third"])
    model._get_query_embedding("fourth")

    assert runtime.kwargs == [{"normalize_embeddings": True}] * 3
