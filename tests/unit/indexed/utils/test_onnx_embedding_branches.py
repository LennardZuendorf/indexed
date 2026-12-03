"""Branches of the ONNX runtime that need no model: config reads and batching.

The parity tests in this file's sibling require the real export; these do not, so
the fallback and empty-input paths stay covered on a machine with no model.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from indexed.utils import onnx_embedding


def _bare_model(dimension: int = 4):
    """An ``OnnxEmbeddingModel`` with no session — enough to exercise ``encode``."""
    model = object.__new__(onnx_embedding.OnnxEmbeddingModel)
    model.max_seq_length = 8
    model._dimension = dimension
    model._inputs = frozenset()
    return model


def test_graph_path_points_at_the_snapshot_export(tmp_path: Path) -> None:
    assert onnx_embedding.graph_path(tmp_path) == tmp_path / "onnx" / "model.onnx"


def _pipeline_snapshot(tmp_path: Path, modules: list[dict]) -> Path:
    (tmp_path / "modules.json").write_text(json.dumps(modules))
    return tmp_path


def _module(path: str, kind: str) -> dict:
    return {"path": path, "type": f"sentence_transformers.models.{kind}"}


def _json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))


def _dense_module(
    snap: Path,
    *,
    in_features: int = 4,
    out_features: int = 2,
    activation: str = "torch.nn.modules.activation.Tanh",
    weights: bool = True,
    bias: bool = True,
    path: str = "2_Dense",
) -> None:
    """A Dense module on disk: its config plus (optionally) its safetensors head."""
    _json(
        snap / path / "config.json",
        {
            "in_features": in_features,
            "out_features": out_features,
            "bias": bias,
            "activation_function": activation,
        },
    )
    if not weights:
        return
    from safetensors.numpy import save_file

    tensors: dict[str, np.ndarray] = {
        "linear.weight": np.zeros((out_features, in_features), dtype=np.float32)
    }
    if bias:
        tensors["linear.bias"] = np.zeros(out_features, dtype=np.float32)
    save_file(tensors, str(snap / path / "model.safetensors"))


def _pooling(snap: Path, path: str = "1_Pooling", **config: object) -> None:
    _json(snap / path / "config.json", config)


def test_pipeline_check_accepts_the_mean_pooling_pipeline(tmp_path: Path) -> None:
    """The default model's own registry: Transformer + mean Pooling + Normalize."""
    snap = _pipeline_snapshot(
        tmp_path,
        [
            _module("", "Transformer"),
            _module("1_Pooling", "Pooling"),
            _module("2_Normalize", "Normalize"),
        ],
    )
    (snap / "1_Pooling").mkdir()
    (snap / "1_Pooling" / "config.json").write_text(
        json.dumps({"pooling_mode_mean_tokens": True})
    )
    assert onnx_embedding.pipeline_check(snap) == (True, "")


def test_pipeline_check_accepts_a_dense_head(tmp_path: Path) -> None:
    """A `Dense` head is a numpy matmul, so distiluse keeps the fast backend."""
    snap = _pipeline_snapshot(
        tmp_path,
        [
            _module("", "Transformer"),
            _module("1_Pooling", "Pooling"),
            _module("2_Dense", "Dense"),
            _module("3_Normalize", "Normalize"),
        ],
    )
    _pooling(snap, word_embedding_dimension=4, pooling_mode_mean_tokens=True)
    _dense_module(snap, in_features=4, out_features=2)

    assert onnx_embedding.pipeline_check(snap) == (True, "")

    plan, _ = onnx_embedding._build_pipeline(snap)
    assert plan is not None
    assert plan.dimension == 2  # the head's width, not the graph's 4
    assert plan.normalizes is True


def test_pipeline_check_refuses_a_head_published_only_as_a_torch_checkpoint(
    tmp_path: Path,
) -> None:
    """Reading a `.bin` head would import torch — the thing the backend avoids."""
    snap = _pipeline_snapshot(tmp_path, [_module("2_Dense", "Dense")])
    _dense_module(snap, weights=False)
    (snap / "2_Dense" / "pytorch_model.bin").write_bytes(b"not a checkpoint")

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "torch checkpoint" in reason


def test_pipeline_check_refuses_a_head_with_no_weights_at_all(tmp_path: Path) -> None:
    snap = _pipeline_snapshot(tmp_path, [_module("2_Dense", "Dense")])
    _dense_module(snap, weights=False)

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "no weights" in reason


def test_pipeline_check_refuses_an_activation_numpy_cannot_reproduce(
    tmp_path: Path,
) -> None:
    """GELU's torch default is approximate: refuse rather than drift."""
    snap = _pipeline_snapshot(tmp_path, [_module("2_Dense", "Dense")])
    _dense_module(snap, activation="torch.nn.modules.activation.GELU")

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "activates with" in reason


def test_pipeline_check_refuses_a_head_whose_weights_disagree_with_its_config(
    tmp_path: Path,
) -> None:
    snap = _pipeline_snapshot(tmp_path, [_module("2_Dense", "Dense")])
    _dense_module(snap, in_features=4, out_features=2)
    from safetensors.numpy import save_file

    save_file(
        {"linear.weight": np.zeros((2, 2), dtype=np.float32)},
        str(snap / "2_Dense" / "model.safetensors"),
    )

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "weights are" in reason


def test_pipeline_check_refuses_a_bias_the_weights_do_not_carry(
    tmp_path: Path,
) -> None:
    snap = _pipeline_snapshot(tmp_path, [_module("2_Dense", "Dense")])
    _dense_module(snap, in_features=4, out_features=2)
    from safetensors.numpy import save_file

    save_file(
        {"linear.weight": np.zeros((2, 4), dtype=np.float32)},
        str(snap / "2_Dense" / "model.safetensors"),
    )

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "bias" in reason


def test_pipeline_check_refuses_a_head_that_pools_a_different_width(
    tmp_path: Path,
) -> None:
    snap = _pipeline_snapshot(
        tmp_path, [_module("1_Pooling", "Pooling"), _module("2_Dense", "Dense")]
    )
    _pooling(snap, word_embedding_dimension=8, pooling_mode_mean_tokens=True)
    _dense_module(snap, in_features=4, out_features=2)

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "expects 4 inputs" in reason


def test_pipeline_check_accepts_cls_pooling(tmp_path: Path) -> None:
    """Not every export pools by mean; CLS is one column of the same graph."""
    snap = _pipeline_snapshot(
        tmp_path, [_module("1_Pooling", "Pooling"), _module("2_Normalize", "Normalize")]
    )
    _pooling(snap, word_embedding_dimension=4, pooling_mode_cls_token=True)

    assert onnx_embedding.pipeline_check(snap) == (True, "")


def test_pipeline_check_accepts_concatenated_pooling_strategies(
    tmp_path: Path,
) -> None:
    """ST concatenates cls+mean into one 2×width vector; so does the runtime."""
    snap = _pipeline_snapshot(tmp_path, [_module("1_Pooling", "Pooling")])
    _pooling(
        snap,
        word_embedding_dimension=4,
        pooling_mode_cls_token=True,
        pooling_mode_mean_tokens=True,
    )

    plan, reason = onnx_embedding._build_pipeline(snap)

    assert (plan is not None, reason) == (True, "")
    assert plan is not None
    assert plan.dimension == 8


def test_pipeline_check_reads_a_six_x_pooling_mode_name(tmp_path: Path) -> None:
    snap = _pipeline_snapshot(tmp_path, [_module("1_Pooling", "Pooling")])
    _pooling(snap, embedding_dimension=4, pooling_mode="cls")

    plan, _ = onnx_embedding._build_pipeline(snap)

    assert plan is not None
    assert plan.dimension == 4


def test_pipeline_check_refuses_weighted_mean_pooling(tmp_path: Path) -> None:
    snap = _pipeline_snapshot(tmp_path, [_module("1_Pooling", "Pooling")])
    _pooling(snap, word_embedding_dimension=4, pooling_mode_weightedmean_tokens=True)

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "weightedmean" in reason


def test_pipeline_check_refuses_a_module_it_does_not_reproduce(
    tmp_path: Path,
) -> None:
    snap = _pipeline_snapshot(tmp_path, [_module("2_LayerNorm", "LayerNorm")])

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "'2_LayerNorm' is a LayerNorm module" in reason


def test_pipeline_check_refuses_modules_out_of_pipeline_order(
    tmp_path: Path,
) -> None:
    snap = _pipeline_snapshot(
        tmp_path, [_module("2_Dense", "Dense"), _module("1_Pooling", "Pooling")]
    )
    _dense_module(snap)
    _pooling(snap, word_embedding_dimension=4, pooling_mode_mean_tokens=True)

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "out of pipeline order" in reason


def test_pipeline_check_refuses_a_normalize_that_targets_tokens(
    tmp_path: Path,
) -> None:
    snap = _pipeline_snapshot(tmp_path, [_module("2_Normalize", "Normalize")])
    _json(
        snap / "2_Normalize" / "config.json",
        {"module_input_name": "token_embeddings"},
    )

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "token_embeddings" in reason


def test_pipeline_check_refuses_a_pooling_that_excludes_the_prompt(
    tmp_path: Path,
) -> None:
    """Prompt exclusion needs token spans the tokenizer adapter does not track."""
    snap = _pipeline_snapshot(tmp_path, [_module("1_Pooling", "Pooling")])
    _pooling(
        snap,
        word_embedding_dimension=4,
        pooling_mode_mean_tokens=True,
        include_prompt=False,
    )

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "prompt" in reason


def test_pipeline_check_refuses_a_registry_with_no_pooling(tmp_path: Path) -> None:
    """A Normalize over token rows is not an embedding: refuse, do not guess."""
    snap = _pipeline_snapshot(tmp_path, [_module("2_Normalize", "Normalize")])

    ok, reason = onnx_embedding.pipeline_check(snap)

    assert ok is False
    assert "no Pooling module" in reason


def test_model_construction_refuses_an_unreproducible_pipeline(tmp_path: Path) -> None:
    """The constructor refuses before onnxruntime is asked for a graph it lacks."""
    snap = _pipeline_snapshot(tmp_path, [_module("1_Pooling", "Pooling")])
    _pooling(snap, word_embedding_dimension=4, pooling_mode_lasttoken=True)

    with pytest.raises(ValueError, match="lasttoken"):
        onnx_embedding.OnnxEmbeddingModel(snap)


def test_pipeline_check_allows_a_snapshot_without_a_registry(tmp_path: Path) -> None:
    assert onnx_embedding.pipeline_check(tmp_path) == (True, "")


def test_config_reads_fall_back_when_files_are_missing(tmp_path: Path) -> None:
    assert onnx_embedding._read_max_seq_length(tmp_path) == 256
    assert onnx_embedding._read_dimension(tmp_path) == 384


def test_config_reads_fall_back_when_files_are_corrupt(tmp_path: Path) -> None:
    (tmp_path / "sentence_bert_config.json").write_text("{not json")
    (tmp_path / "config.json").write_text('{"max_seq_length": 0}')
    assert onnx_embedding._read_max_seq_length(tmp_path) == 256

    (tmp_path / "config.json").write_text('{"hidden_size": "big"}')
    assert onnx_embedding._read_dimension(tmp_path) == 384


def test_config_reads_use_the_declared_values(tmp_path: Path) -> None:
    (tmp_path / "sentence_bert_config.json").write_text(
        json.dumps({"max_seq_length": 128})
    )
    (tmp_path / "config.json").write_text(json.dumps({"hidden_size": 384}))
    assert onnx_embedding._read_max_seq_length(tmp_path) == 128
    assert onnx_embedding._read_dimension(tmp_path) == 384


def test_encode_of_nothing_returns_a_shaped_empty_array() -> None:
    model = _bare_model()

    empty = model.encode([])

    assert empty.shape == (0, 4)
    assert empty.dtype == np.float32


def test_encode_splits_batches_and_honours_normalize_flag() -> None:
    model = _bare_model()
    calls: list[tuple[int, bool]] = []

    def fake_batch(texts, normalize):  # type: ignore[no-untyped-def]
        calls.append((len(texts), normalize))
        return np.ones((len(texts), 4), dtype=np.float32)

    model._encode_batch = fake_batch  # type: ignore[method-assign]

    vectors = model.encode(["a", "b", "c"], batch_size=2, normalize_embeddings=False)

    assert vectors.shape == (3, 4)
    assert calls == [(2, False), (1, False)]

    single = model.encode("only one", batch_size=0)
    assert single.shape == (4,)  # batch_size is clamped to at least 1
    assert calls[-1] == (1, False)  # ST's encode() default: no normalisation


def test_encode_ignores_the_kwargs_only_torch_understands() -> None:
    model = _bare_model()
    model._encode_batch = lambda texts, normalize: np.zeros(  # type: ignore[method-assign]
        (len(texts), 4), dtype=np.float32
    )

    vectors = model.encode(
        ["x"], show_progress_bar=True, convert_to_numpy=True, device="cpu"
    )

    assert vectors.shape == (1, 4)


def _hidden_and_mask() -> tuple[np.ndarray, np.ndarray]:
    """Two rows whose pooled values are exact: row 0 is right-padded."""
    hidden = np.zeros((2, 3, 2), dtype=np.float32)
    hidden[0] = [[1.0, 0.0], [3.0, 0.0], [5.0, 0.0]]  # third token is padding
    hidden[1] = [[2.0, 4.0], [0.0, 6.0], [8.0, 8.0]]
    attention = np.array([[1, 1, 0], [1, 1, 1]], dtype=np.int64)
    return hidden, attention


def test_pooling_mean_ignores_padding() -> None:
    hidden, attention = _hidden_and_mask()

    pooled = onnx_embedding._Pooling(("mean",), 2).apply(hidden, attention)

    assert np.allclose(pooled, [[2.0, 0.0], [10.0 / 3.0, 6.0]], atol=1e-6)


def test_activations_are_torch_elementwise_math() -> None:
    values = np.array([-1.0, 0.0, 2.0], dtype=np.float32)

    assert np.allclose(onnx_embedding._activate("identity", values), values)
    assert np.allclose(onnx_embedding._activate("tanh", values), np.tanh(values))
    assert np.allclose(onnx_embedding._activate("relu", values), [0.0, 0.0, 2.0])
    assert np.allclose(
        onnx_embedding._activate("sigmoid", values), 1.0 / (1.0 + np.exp(-values))
    )
    with pytest.raises(ValueError, match="unsupported activation"):
        onnx_embedding._activate("gelu", values)


def test_pooling_mean_sqrt_len_divides_by_the_root_of_the_length() -> None:
    hidden, attention = _hidden_and_mask()

    pooled = onnx_embedding._Pooling(("mean_sqrt_len_tokens",), 2).apply(
        hidden, attention
    )

    assert np.allclose(pooled[0], [4.0 / np.sqrt(2.0), 0.0], atol=1e-6)


def test_pooling_cls_takes_the_first_attended_token() -> None:
    hidden, attention = _hidden_and_mask()

    pooled = onnx_embedding._Pooling(("cls",), 2).apply(hidden, attention)

    assert np.allclose(pooled, [[1.0, 0.0], [2.0, 4.0]], atol=1e-6)


def test_pooling_max_ignores_padding() -> None:
    hidden, attention = _hidden_and_mask()

    pooled = onnx_embedding._Pooling(("max",), 2).apply(hidden, attention)

    assert np.allclose(pooled, [[3.0, 0.0], [8.0, 8.0]], atol=1e-6)


def test_pooling_concatenates_modes_in_the_declared_order() -> None:
    hidden, attention = _hidden_and_mask()

    pooled = onnx_embedding._Pooling(("cls", "mean"), 2).apply(hidden, attention)

    assert np.allclose(pooled[0], [1.0, 0.0, 2.0, 0.0], atol=1e-6)


def test_pipeline_projects_with_the_head_then_normalises(tmp_path: Path) -> None:
    """The head's matmul and bias, then unit length — pinned on exact numbers."""
    snap = _pipeline_snapshot(
        tmp_path,
        [
            _module("1_Pooling", "Pooling"),
            _module("2_Dense", "Dense"),
            _module("3_Normalize", "Normalize"),
        ],
    )
    _pooling(snap, word_embedding_dimension=2, pooling_mode_mean_tokens=True)
    _dense_module(
        snap,
        in_features=2,
        out_features=2,
        activation="torch.nn.modules.linear.Identity",
    )
    from safetensors.numpy import save_file

    save_file(
        {
            "linear.weight": np.eye(2, dtype=np.float32),
            "linear.bias": np.array([0.0, 1.0], dtype=np.float32),
        },
        str(snap / "2_Dense" / "model.safetensors"),
    )
    plan, reason = onnx_embedding._build_pipeline(snap)
    assert plan is not None, reason
    hidden, attention = _hidden_and_mask()

    vectors = plan.apply(hidden, attention, normalize=True)

    expected = np.array([[2.0, 1.0], [10.0 / 3.0, 7.0]], dtype=np.float32)
    expected /= np.linalg.norm(expected, axis=1, keepdims=True)
    assert np.allclose(vectors, expected, atol=1e-6)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)


def test_pipeline_normalises_when_the_model_declares_no_normalize(
    tmp_path: Path,
) -> None:
    """`encode(normalize_embeddings=True)` is ST's contract for headless models too."""
    snap = _pipeline_snapshot(tmp_path, [_module("1_Pooling", "Pooling")])
    _pooling(snap, word_embedding_dimension=2, pooling_mode_mean_tokens=True)
    plan, reason = onnx_embedding._build_pipeline(snap)
    assert plan is not None, reason
    hidden, attention = _hidden_and_mask()

    vectors = plan.apply(hidden, attention, normalize=True)

    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)
    # Mean pooling by hand: row 0 = [2, 0], row 1 = [10/3, 6].
    expected = np.array([[2.0, 0.0], [10.0 / 3.0, 6.0]], dtype=np.float32)
    expected /= np.linalg.norm(expected, axis=1, keepdims=True)
    assert np.allclose(vectors, expected, atol=1e-6)
