"""The ONNX backend must be the *same* embedding as torch, not merely faster.

Cold start (card t_8435cd02) is only worth fixing if the swap is invisible in
results: `load_model` now prefers the snapshot's ONNX export, so every stored
vector and every query vector comes from a different runtime than before. This
net pins the two runtimes to each other on real texts — vectors, dimension,
token window and tokenisation — so "faster" can never drift into "different".
"""

from __future__ import annotations

from pathlib import Path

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


def _dense_snapshot(source: Path, target: Path, modules: list[dict]) -> Path:
    """A snapshot that points at the cached model's files with its own registry.

    The export carries the Transformer only, so a Dense head or CLS pooling is
    the registry plus numpy — the same graph either way. Symlinks keep it cheap.
    """
    import json

    target.mkdir(parents=True)
    (target / "onnx").mkdir()
    for index, entry in enumerate(modules):
        # sentence-transformers indexes modules by name, and a real registry
        # always carries both keys.
        entry.setdefault("idx", index)
        entry.setdefault("name", str(index))
    for name in (
        "config.json",
        "config_sentence_transformers.json",
        "model.safetensors",
        "sentence_bert_config.json",
        "special_tokens_map.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "vocab.txt",
        "onnx/model.onnx",
        "onnx/model.onnx_data",
    ):
        origin = source / name
        if origin.is_file():
            (target / name).symlink_to(origin)
    (target / "modules.json").write_text(json.dumps(modules))
    return target


def _module(path: str, kind: str) -> dict:
    return {"path": path, "type": f"sentence_transformers.models.{kind}"}


def _pooling(target: Path, **config: object) -> None:
    import json

    (target / "1_Pooling").mkdir()
    (target / "1_Pooling" / "config.json").write_text(json.dumps(config))


def _dense_head(target: Path, in_features: int, out_features: int) -> None:
    import json

    import numpy as np
    from safetensors.numpy import save_file

    (target / "2_Dense").mkdir()
    (target / "2_Dense" / "config.json").write_text(
        json.dumps(
            {
                "in_features": in_features,
                "out_features": out_features,
                "bias": True,
                "activation_function": "torch.nn.modules.activation.Tanh",
            }
        )
    )
    weights = np.random.default_rng(0).standard_normal((out_features, in_features))
    save_file(
        {
            "linear.weight": (weights * 0.02).astype(np.float32),
            "linear.bias": np.zeros(out_features, dtype=np.float32),
        },
        str(target / "2_Dense" / "model.safetensors"),
    )


def _normalize(target: Path) -> None:
    (target / "3_Normalize").mkdir()
    (target / "3_Normalize" / "config.json").write_text("{}")


def _pair(target: Path, dimension: int):
    """The ONNX and torch vectors for ``TEXTS`` on ``target``, with the diff."""
    from sentence_transformers import SentenceTransformer

    from indexed.utils.onnx_embedding import OnnxEmbeddingModel

    onnx_model = OnnxEmbeddingModel(target)
    onnx_vectors = onnx_model.encode(TEXTS, batch_size=8)
    torch_model = SentenceTransformer(str(target), local_files_only=True)
    torch_vectors = torch_model.encode(
        TEXTS, batch_size=8, show_progress_bar=False, convert_to_numpy=True
    )

    assert onnx_model.get_embedding_dimension() == dimension
    assert torch_model.get_embedding_dimension() == dimension
    assert onnx_vectors.shape == torch_vectors.shape == (len(TEXTS), dimension)
    return onnx_vectors, torch_vectors


def test_onnx_dense_head_matches_torch(tmp_path):
    """A Dense head (pool → 384→512 tanh → Normalize) is the same embedding.

    This is distiluse's shape: the export is the Transformer, the head is a
    numpy matmul over `2_Dense/model.safetensors`, and the width is the head's
    512 rather than the graph's 384.
    """
    snapshot = _snapshot()
    if not _onnx_graph(snapshot):
        pytest.skip("no ONNX export in the cached snapshot")

    target = _dense_snapshot(
        Path(snapshot),
        tmp_path / "dense",
        [
            _module("", "Transformer"),
            _module("1_Pooling", "Pooling"),
            _module("2_Dense", "Dense"),
            _module("3_Normalize", "Normalize"),
        ],
    )
    _pooling(target, word_embedding_dimension=384, pooling_mode_mean_tokens=True)
    _dense_head(target, in_features=384, out_features=512)
    _normalize(target)

    from indexed.utils.onnx_embedding import pipeline_check

    assert pipeline_check(target) == (True, ""), "the head must not be refused"

    onnx_vectors, torch_vectors = _pair(target, 512)

    import numpy as np

    largest = float(abs(onnx_vectors - torch_vectors).max())
    assert largest < 1e-6, f"ONNX and torch embeddings diverge (max |diff| {largest})"
    cosine = (onnx_vectors * torch_vectors).sum(axis=1)
    assert np.allclose(cosine, 1.0, atol=1e-6)


def test_onnx_cls_pooling_matches_torch(tmp_path):
    """CLS pooling over the same graph, with no head: one column, same vectors."""
    snapshot = _snapshot()
    if not _onnx_graph(snapshot):
        pytest.skip("no ONNX export in the cached snapshot")

    target = _dense_snapshot(
        Path(snapshot),
        tmp_path / "cls",
        [
            _module("", "Transformer"),
            _module("1_Pooling", "Pooling"),
            _module("2_Normalize", "Normalize"),
        ],
    )
    _pooling(target, word_embedding_dimension=384, pooling_mode_cls_token=True)
    (target / "2_Normalize").mkdir()
    (target / "2_Normalize" / "config.json").write_text("{}")

    onnx_vectors, torch_vectors = _pair(target, 384)

    largest = float(abs(onnx_vectors - torch_vectors).max())
    assert largest < 1e-6, f"ONNX and torch embeddings diverge (max |diff| {largest})"
