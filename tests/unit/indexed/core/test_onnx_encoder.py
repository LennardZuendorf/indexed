"""The torch-free encoder: when it may serve a snapshot, and that it agrees.

``onnx_encoder`` is what keeps a one-shot ``indexed search`` off the torch
import (see the module docstring). Two risks are pinned here:

* it must refuse any snapshot it cannot reproduce faithfully — a different
  pooling head, or an extra module before the pooler, would change the vectors
  while still loading;
* when it does serve a snapshot, its vectors must be the torch pipeline's.

Refusal is checked with synthetic snapshots (no model needed). Agreement needs
the real model cache and the ONNX export, so it skips without them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from indexed.core.v1.engine.indexes.embeddings.onnx_encoder import (
    OnnxTextEncoder,
    _TokenizerShim,
    find_onnx_snapshot,
    load_onnx_encoder,
)

_TRANSFORMER = "sentence_transformers.models.Transformer"
_POOLING = "sentence_transformers.models.Pooling"
_NORMALIZE = "sentence_transformers.models.Normalize"

_MEAN_POOLING = {
    "word_embedding_dimension": 384,
    "pooling_mode_cls_token": False,
    "pooling_mode_mean_tokens": True,
    "pooling_mode_max_tokens": False,
    "pooling_mode_mean_sqrt_len_tokens": False,
}


def _snapshot(
    root: Path,
    *,
    onnx_file: str = "onnx/model.onnx",
    modules: list[str] | None = None,
    pooling: dict | None = None,
    onnx_bytes: bytes = b"not-a-real-graph",
) -> Path:
    """Write the parts of a model snapshot ``find_onnx_snapshot`` reads."""
    root.mkdir(parents=True, exist_ok=True)
    model_file = root / onnx_file
    model_file.parent.mkdir(parents=True, exist_ok=True)
    model_file.write_bytes(onnx_bytes)

    pipeline = [_TRANSFORMER, _POOLING, _NORMALIZE] if modules is None else modules
    (root / "modules.json").write_text(
        json.dumps(
            [{"idx": i, "path": "", "type": name} for i, name in enumerate(pipeline)]
        ),
        encoding="utf-8",
    )
    pooling_dir = root / "1_Pooling"
    pooling_dir.mkdir(exist_ok=True)
    (pooling_dir / "config.json").write_text(
        json.dumps(_MEAN_POOLING if pooling is None else pooling), encoding="utf-8"
    )
    (root / "sentence_bert_config.json").write_text(
        json.dumps({"max_seq_length": 256}), encoding="utf-8"
    )
    return root


def test_no_onnx_export_means_fall_back_to_torch(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "snap", onnx_file="onnx/model.onnx")
    (snapshot / "onnx" / "model.onnx").unlink()

    assert find_onnx_snapshot(snapshot) is None


def test_onnx_export_at_repo_root_is_found(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "snap", onnx_file="model.onnx")

    assert find_onnx_snapshot(snapshot) == snapshot / "model.onnx"


def test_mean_pooled_pipeline_is_served(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "snap")

    assert find_onnx_snapshot(snapshot) == snapshot / "onnx" / "model.onnx"


def test_cls_pooling_is_refused(tmp_path: Path) -> None:
    """The graph stops at last_hidden_state; a CLS pooler is not reproducible here."""
    snapshot = _snapshot(
        tmp_path / "snap",
        pooling={**_MEAN_POOLING, "pooling_mode_cls_token": True},
    )

    assert find_onnx_snapshot(snapshot) is None


def test_extra_module_before_the_pooler_is_refused(tmp_path: Path) -> None:
    """A Dense head (or any module after the encoder) changes the vector."""
    snapshot = _snapshot(
        tmp_path / "snap",
        modules=[
            _TRANSFORMER,
            _POOLING,
            "sentence_transformers.models.Dense",
            _NORMALIZE,
        ],
    )

    assert find_onnx_snapshot(snapshot) is None


def test_unknown_module_registry_is_refused(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "snap")
    (snapshot / "modules.json").write_text("{not json", encoding="utf-8")

    assert find_onnx_snapshot(snapshot) is None


def test_corrupt_graph_falls_back_instead_of_raising(tmp_path: Path) -> None:
    """An unreadable export is a reason to use torch, never a failed search."""
    snapshot = _snapshot(tmp_path / "snap", onnx_bytes=b"definitely not an onnx graph")
    (snapshot / "tokenizer.json").write_text("{}", encoding="utf-8")

    assert load_onnx_encoder(snapshot) is None


def test_tokenizer_shim_unwraps_encoding_ids() -> None:
    class _Encoding:
        ids = [101, 2054, 102]

    class _Tokenizer:
        padding_dropped = False
        truncation_dropped = False

        def encode(self, text, add_special_tokens=True):  # noqa: ANN001, ARG002
            return _Encoding()

        def decode(self, ids):  # noqa: ANN001
            return " ".join(str(i) for i in ids)

        def no_padding(self):
            self.padding_dropped = True

        def no_truncation(self):
            self.truncation_dropped = True

    tokenizer = _Tokenizer()
    shim = _TokenizerShim(tokenizer)

    assert shim.encode("hi") == [101, 2054, 102]
    assert shim.decode([1, 2]) == "1 2"

    shim.reset_sequence_settings()
    assert tokenizer.padding_dropped and tokenizer.truncation_dropped


# -- agreement with the torch pipeline (needs the cached model) --------------


def _cached_snapshot(monkeypatch: pytest.MonkeyPatch) -> Path:
    """The cached default-model snapshot, skipping when it cannot serve ONNX.

    The session's config sandbox repoints ``Path.home()``, so the real Hub cache
    has to be named explicitly — otherwise every run would look uncached and
    skip, and the agreement below would never be checked anywhere.
    """
    from indexed.core.v1.engine.indexes.embeddings.model_manager import (
        DEFAULT_MODEL,
        _resolve_snapshot_path,
        is_model_cached,
    )

    real_hf_home = Path(
        os.environ.get("HF_HOME")
        or Path(os.environ.get("HOME", "~")).expanduser() / ".cache" / "huggingface"
    )
    monkeypatch.setenv("HF_HOME", str(real_hf_home))
    if not is_model_cached(DEFAULT_MODEL):
        pytest.skip("embedding model not cached")
    snapshot = Path(_resolve_snapshot_path(DEFAULT_MODEL))
    if find_onnx_snapshot(snapshot) is None:
        pytest.skip("cached model has no ONNX export (`indexed init` fetches it)")
    return snapshot


@pytest.mark.slow
def test_onnx_vectors_match_the_torch_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _cached_snapshot(monkeypatch)

    import numpy as np

    encoder = OnnxTextEncoder(snapshot)
    texts = [
        "How does an MCP request get its collection scope",
        "a short one",
        "an intentionally longer sentence about retrieval ranking, chunking and "
        "the abstention floor, well inside the model window but not trivial",
    ]

    from sentence_transformers import SentenceTransformer

    torch_model = SentenceTransformer(str(snapshot), local_files_only=True)
    torch_vectors = torch_model.encode(texts, show_progress_bar=False)
    onnx_vectors = encoder.encode(texts)

    assert onnx_vectors.shape == torch_vectors.shape
    max_delta = float(np.abs(onnx_vectors - torch_vectors).max())
    assert max_delta < 1e-5, f"ONNX and torch disagree by {max_delta}"

    # A single string keeps SentenceTransformer's 1-D return shape: the
    # search path embeds one query and FAISS expects a flat vector.
    single = encoder.encode(texts[0])
    assert single.shape == torch_vectors[0].shape
    assert encoder.get_embedding_dimension() == torch_vectors.shape[1]
    assert encoder.max_seq_length == torch_model.max_seq_length


@pytest.mark.slow
def test_tokenizer_ids_match_the_transformers_tokenizer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _cached_snapshot(monkeypatch)

    from transformers import AutoTokenizer

    encoder = OnnxTextEncoder(snapshot)
    reference = AutoTokenizer.from_pretrained(str(snapshot), local_files_only=True)
    texts = [
        "How does an MCP request get its collection scope",
        "index create files --exclude is silently ignored",
        "ünïcode and 数字 together",
    ]

    for text in texts:
        # padding=False explicitly: this tokenizer's config asks transformers
        # for a fixed width, and the shim's job is the unpadded id list (the
        # over-window guard counts real tokens, padding would hide them).
        reference_ids = reference(
            text, add_special_tokens=False, padding=False, truncation=False
        )["input_ids"]
        assert (
            encoder.tokenizer.encode(text, add_special_tokens=False) == reference_ids
        ), f"token ids differ from the transformers tokenizer for {text!r}"
