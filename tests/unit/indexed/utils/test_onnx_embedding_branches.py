"""Branches of the ONNX runtime that need no model: config reads and batching.

The parity tests in this file's sibling require the real export; these do not, so
the fallback and empty-input paths stay covered on a machine with no model.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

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


def test_pipeline_check_refuses_a_dense_head(tmp_path: Path) -> None:
    """distiluse's 768→512 Dense head is not in the export: vectors would move."""
    snap = _pipeline_snapshot(
        tmp_path,
        [_module("", "Transformer"), _module("2_Dense", "Dense")],
    )
    ok, reason = onnx_embedding.pipeline_check(snap)
    assert ok is False
    assert "Dense" in reason


def test_pipeline_check_refuses_non_mean_pooling(tmp_path: Path) -> None:
    snap = _pipeline_snapshot(tmp_path, [_module("1_Pooling", "Pooling")])
    (snap / "1_Pooling").mkdir()
    (snap / "1_Pooling" / "config.json").write_text(
        json.dumps({"pooling_mode_cls_token": True, "pooling_mode_mean_tokens": True})
    )
    ok, reason = onnx_embedding.pipeline_check(snap)
    assert ok is False
    assert "pooling" in reason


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
    assert calls[-1] == (1, True)


def test_encode_ignores_the_kwargs_only_torch_understands() -> None:
    model = _bare_model()
    model._encode_batch = lambda texts, normalize: np.zeros(  # type: ignore[method-assign]
        (len(texts), 4), dtype=np.float32
    )

    vectors = model.encode(
        ["x"], show_progress_bar=True, convert_to_numpy=True, device="cpu"
    )

    assert vectors.shape == (1, 4)
