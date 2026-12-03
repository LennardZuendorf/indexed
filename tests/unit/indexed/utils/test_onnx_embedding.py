"""The ONNX backend must be the *same* embedding as torch, not merely faster.

Cold start (card t_8435cd02) is only worth fixing if the swap is invisible in
results: `load_model` now prefers the snapshot's ONNX export, so every stored
vector and every query vector comes from a different runtime than before. This
net pins the two runtimes to each other on real texts — vectors, dimension,
token window and tokenisation — so "faster" can never drift into "different".
"""

from __future__ import annotations

import pytest

from tests.conftest import model_available

pytestmark = pytest.mark.skipif(
    not model_available(),
    reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
)

MODEL_NAME = "all-MiniLM-L6-v2"

# Plain, code-shaped and over-window text: the last one is what the chunker's
# window handling depends on (bug A4).
TEXTS = [
    "how does the search relevance floor work",
    "def load_model(model_name: str) -> SentenceTransformer:",
    "What is the capital of France?",
    " ".join(f"token{i}" for i in range(400)),
]


def _snapshot() -> str:
    """The cached snapshot, or skip — the suite may run with an isolated cache.

    CI exports ``HF_HUB_CACHE`` (as the rest of the model-backed nets assume);
    a local run without it falls back to ``~/.cache/huggingface``, sandboxed
    per session. Either way, "no model here" is a skip with the reason, never
    an assertion failure about the wrong thing.
    """
    from indexed.core.v1.engine.indexes.embeddings.model_manager import (
        _select_cached_snapshot,
    )

    snapshot = _select_cached_snapshot(MODEL_NAME)
    if snapshot is None:
        pytest.skip("embedding model not reachable in this process's HF cache")
    return str(snapshot)


def _onnx_graph(snapshot: str) -> bool:
    from pathlib import Path

    return (Path(snapshot) / "onnx" / "model.onnx").is_file()


def test_onnx_embeddings_match_torch():
    snapshot = _snapshot()
    if not _onnx_graph(snapshot):
        pytest.skip(
            "no ONNX export in the cached snapshot (re-acquire it, or this run "
            "would silently keep exercising only the torch backend)"
        )

    from indexed.utils.onnx_embedding import OnnxEmbeddingModel

    onnx_model = OnnxEmbeddingModel(snapshot)
    onnx_vectors = onnx_model.encode(TEXTS, batch_size=8, convert_to_numpy=True)

    from sentence_transformers import SentenceTransformer

    torch_model = SentenceTransformer(snapshot, local_files_only=True)
    torch_vectors = torch_model.encode(
        TEXTS, batch_size=8, show_progress_bar=False, convert_to_numpy=True
    )

    assert onnx_vectors.shape == torch_vectors.shape == (len(TEXTS), 384)
    assert onnx_model.max_seq_length == torch_model.max_seq_length
    assert onnx_model.get_embedding_dimension() == torch_model.get_embedding_dimension()

    largest = float(abs(onnx_vectors - torch_vectors).max())
    assert largest < 1e-5, f"ONNX and torch embeddings diverge (max |diff| {largest})"

    # Identical ranking, not just similar vectors: the dot products of every
    # pair keep the same order under both runtimes.
    assert (onnx_vectors @ onnx_vectors.T).argsort(axis=1).tolist() == (
        torch_vectors @ torch_vectors.T
    ).argsort(axis=1).tolist()


def test_onnx_tokenizer_counting_does_not_truncate():
    """Over-window detection counts FULL token lengths (bug A4)."""
    snapshot = _snapshot()
    if not _onnx_graph(snapshot):
        pytest.skip("no ONNX export in the cached snapshot")

    from indexed.utils.onnx_embedding import OnnxEmbeddingModel

    model = OnnxEmbeddingModel(snapshot)
    over_window = TEXTS[-1]
    token_ids = model.tokenizer.encode(over_window, add_special_tokens=False)

    assert len(token_ids) > model.max_seq_length, (
        "the counting tokenizer truncated: a long text would look short, the "
        "over-window path would never run, and its tail would be dropped"
    )
    # The window path decodes token slices back to text; keep that round-trip.
    assert "token0" in model.tokenizer.decode(token_ids[:8])


def test_onnx_encode_accepts_a_single_string():
    snapshot = _snapshot()
    if not _onnx_graph(snapshot):
        pytest.skip("no ONNX export in the cached snapshot")

    import numpy as np

    from indexed.utils.onnx_embedding import OnnxEmbeddingModel

    model = OnnxEmbeddingModel(snapshot)
    vector = model.encode(TEXTS[0])

    assert vector.shape == (384,)
    assert np.isclose(np.linalg.norm(vector), 1.0, atol=1e-5)
