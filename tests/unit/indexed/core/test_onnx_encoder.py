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
from types import SimpleNamespace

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


# -- the encoder's own surface, with a fake graph (no model, no torch) -------


class _FakeEncoding:
    def __init__(self, ids: list[int]) -> None:
        self.ids = ids
        self.attention_mask = [1] * len(ids)


class _FakeTokenizer:
    """Deterministic token ids: one per character, bracketed by specials."""

    truncation: int | None = None
    padding_dropped = False
    truncation_dropped = False

    @classmethod
    def from_file(cls, path: str) -> "_FakeTokenizer":  # noqa: ARG003
        return cls()

    def enable_truncation(self, max_length: int) -> None:
        self.truncation = max_length

    def no_padding(self) -> None:
        self.padding_dropped = True

    def no_truncation(self) -> None:
        self.truncation_dropped = True

    def encode(self, text: str, add_special_tokens: bool = True) -> _FakeEncoding:
        body = [ord(char) % 5 + 2 for char in text]
        return _FakeEncoding(([101] + body + [102]) if add_special_tokens else body)

    def encode_batch(self, texts: list[str]) -> list[_FakeEncoding]:
        return [self.encode(text) for text in texts]

    def decode(self, ids: list[int]) -> str:
        return ",".join(str(i) for i in ids)


class _FakeSession:
    """Stands in for the ONNX graph: one hot per position, pad marked in dim 3."""

    calls: list[dict] = []
    inputs = ["input_ids", "attention_mask", "token_type_ids"]
    shape = ["batch_size", "sequence_length", 4]

    def __init__(self, path: str, providers=None) -> None:  # noqa: ARG002
        self.path = path
        _FakeSession.calls = []

    def get_inputs(self):
        return [SimpleNamespace(name=name) for name in self.inputs]

    def get_outputs(self):
        return [SimpleNamespace(shape=self.shape)]

    def run(self, output_names, feeds):  # noqa: ANN001, ARG002
        import numpy as np

        _FakeSession.calls.append(feeds)
        ids = feeds["input_ids"]
        embeddings = np.zeros((*ids.shape, 4), dtype=np.float32)
        embeddings[..., 0] = (ids != 0).astype(np.float32)  # a real token
        embeddings[..., 3] = (ids == 0).astype(np.float32)  # padding
        return [embeddings]


@pytest.fixture
def fake_encoder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An ``OnnxTextEncoder`` over a synthetic snapshot and a fake graph."""
    import tokenizers

    from indexed.core.v1.engine.indexes.embeddings import onnx_encoder

    snapshot = _snapshot(tmp_path / "snap")
    (snapshot / "tokenizer.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(tokenizers.Tokenizer, "from_file", _FakeTokenizer.from_file)
    monkeypatch.setattr("onnxruntime.InferenceSession", _FakeSession)
    return onnx_encoder.OnnxTextEncoder(snapshot)


def test_encoder_pools_over_the_mask_and_normalizes(fake_encoder) -> None:
    """Padding is excluded from the mean (its marker lives in dim 3) and the
    result is unit length — the two things ``SentenceTransformer`` does after
    the graph."""
    import numpy as np

    vector = fake_encoder.encode("hello")
    assert vector.shape == (4,)
    assert np.isclose(np.linalg.norm(vector), 1.0, atol=1e-6)
    assert vector[3] == pytest.approx(0.0, abs=1e-6), "padding leaked into the pool"


def test_encoder_batches_and_pads_rows_independently(fake_encoder) -> None:
    import numpy as np

    vectors = fake_encoder.encode(["a", "a much longer text"], batch_size=8)
    assert vectors.shape == (2, 4)

    single = fake_encoder.encode("a")
    assert single.shape == (4,)
    assert np.allclose(vectors[0], single, atol=1e-6)


def test_encoder_splits_large_inputs_into_batches(fake_encoder) -> None:
    fake_encoder.encode(["one", "two", "three"], batch_size=1)
    assert len(_FakeSession.calls) == 3, "batch_size must bound each graph call"


def test_encoder_returns_a_shaped_empty_batch(fake_encoder) -> None:
    empty = fake_encoder.encode([])
    assert empty.shape == (0, 4)


def test_encoder_reports_its_contract(fake_encoder) -> None:
    assert fake_encoder.max_seq_length == 256
    assert fake_encoder.get_embedding_dimension() == 4
    assert fake_encoder.embedding_dimension == 4
    assert fake_encoder.tokenizer.encode("hi") == [
        101,
        ord("h") % 5 + 2,
        ord("i") % 5 + 2,
        102,
    ]


def test_encoder_feeds_token_type_ids_only_when_the_graph_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tokenizers

    from indexed.core.v1.engine.indexes.embeddings import onnx_encoder

    class _WithoutTokenTypes(_FakeSession):
        inputs = ["input_ids", "attention_mask"]

    snapshot = _snapshot(tmp_path / "snap")
    (snapshot / "tokenizer.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(tokenizers.Tokenizer, "from_file", _FakeTokenizer.from_file)
    monkeypatch.setattr("onnxruntime.InferenceSession", _WithoutTokenTypes)

    encoder = onnx_encoder.OnnxTextEncoder(snapshot)
    encoder.encode("hi")

    assert set(_FakeSession.calls[-1]) == {"input_ids", "attention_mask"}


def test_encoder_rejects_a_snapshot_without_a_tokenizer(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "snap")

    with pytest.raises(ValueError, match="tokenizer.json"):
        OnnxTextEncoder(snapshot)


def test_dimension_falls_back_to_the_pooler_config_when_the_graph_is_dynamic(
    tmp_path: Path,
) -> None:
    from indexed.core.v1.engine.indexes.embeddings.onnx_encoder import (
        _embedding_dimension,
    )

    snapshot = _snapshot(tmp_path / "snap")
    # A dynamic last axis (a string, not an int) means the graph does not say;
    # the pooler config's word_embedding_dimension does.
    assert _embedding_dimension(snapshot, ["batch_size", "sequence_length", "d"]) == 384


def test_dimension_raises_when_nothing_declares_it(tmp_path: Path) -> None:
    from indexed.core.v1.engine.indexes.embeddings.onnx_encoder import (
        _embedding_dimension,
    )

    snapshot = _snapshot(tmp_path / "snap")
    (snapshot / "1_Pooling" / "config.json").write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="embedding dimension"):
        _embedding_dimension(snapshot, [])


def test_module_registry_entries_must_be_objects_with_a_type(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "snap")
    (snapshot / "modules.json").write_text(
        json.dumps(["Transformer"]), encoding="utf-8"
    )
    assert find_onnx_snapshot(snapshot) is None

    (snapshot / "modules.json").write_text(json.dumps([{"path": ""}]), encoding="utf-8")
    assert find_onnx_snapshot(snapshot) is None


def test_pooling_config_that_is_not_an_object_is_refused(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "snap")
    (snapshot / "1_Pooling" / "config.json").write_text("[]", encoding="utf-8")

    assert find_onnx_snapshot(snapshot) is None


def test_default_window_when_the_snapshot_does_not_declare_one(tmp_path: Path) -> None:
    from indexed.core.v1.engine.indexes.embeddings.onnx_encoder import (
        DEFAULT_MAX_SEQ_LENGTH,
        _max_seq_length,
    )

    snapshot = _snapshot(tmp_path / "snap")
    (snapshot / "sentence_bert_config.json").unlink()

    assert _max_seq_length(snapshot) == DEFAULT_MAX_SEQ_LENGTH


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
