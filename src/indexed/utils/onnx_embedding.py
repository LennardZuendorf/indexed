"""Torch-free ONNX embedding backend, shared by both engines.

A CLI search is one process per invocation, so it pays its embedding backend's
import on every query. `sentence_transformers` (and LlamaIndex's
`HuggingFaceEmbedding`) imports torch plus torchvision, scipy, sympy and pandas:
2.3 s of import with a warm page cache and up to 34 s cold, against ~100 ms of
actual search. The same MiniLM graph exported to ONNX runs on onnxruntime +
tokenizers + numpy, which import in 63 ms, and reproduces the torch vectors to
1.8e-7 max abs difference (cosine 1.0000001 on all-MiniLM-L6-v2) — a drop-in
backend, not a new embedding space.

It lives in `utils/` because it is a leaf runtime that both `core.v1` and
`core.v2` need and neither may import the other (dependency-direction: the
shared foundation layer may not import upward). Heavy imports are
function-local: importing this module is free.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence, Union

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

_GRAPH_RELPATH = Path("onnx") / "model.onnx"
_MAX_SEQ_FALLBACK = 256
_DIMENSION_FALLBACK = 384
# A batched ONNX run is happy with 32-128; the encode() default matches
# SentenceTransformer's own.
_DEFAULT_BATCH_SIZE = 32
_NORM_EPSILON = 1e-12


def graph_path(snapshot: str | Path) -> Path:
    """The ONNX graph inside ``snapshot``, whether or not it exists."""
    return Path(snapshot) / _GRAPH_RELPATH


class _TokenizerAdapter:
    """The tokenizer surface ``SentenceEmbedder`` calls, over `tokenizers`.

    Two instances load from the same file on purpose. The *counting* one never
    truncates, because ``SentenceEmbedder`` reads full token lengths to find
    over-window texts (truncating there re-hides bug A4: two texts sharing a
    window-sized prefix would embed identically). The *batching* one truncates
    at the model window, so an over-long input cannot reach the graph ragged.
    """

    def __init__(self, tokenizer_path: Path, max_seq_length: int) -> None:
        from tokenizers import Tokenizer

        self._counting = Tokenizer.from_file(str(tokenizer_path))
        self._counting.no_padding()
        self._counting.no_truncation()

        self._batching = Tokenizer.from_file(str(tokenizer_path))
        self._batching.no_padding()
        self._batching.enable_truncation(max_length=max_seq_length)

    def encode(self, text: str, add_special_tokens: bool = True) -> list[int]:
        return list(
            self._counting.encode(text, add_special_tokens=add_special_tokens).ids
        )

    def decode(self, token_ids: Sequence[int]) -> str:
        return self._counting.decode(list(token_ids))

    def encode_batch(self, texts: Sequence[str]) -> list[Any]:
        return list(self._batching.encode_batch(list(texts)))


class OnnxEmbeddingModel:
    """An embedding model loaded from a HuggingFace snapshot's ONNX export."""

    def __init__(self, snapshot: str | Path) -> None:
        import onnxruntime as ort

        root = Path(snapshot)
        self.max_seq_length = _read_max_seq_length(root)
        self._dimension = _read_dimension(root)
        self._tokenizer = _TokenizerAdapter(
            root / "tokenizer.json", self.max_seq_length
        )

        options = ort.SessionOptions()
        # ORT logs a banner per provider at INFO; this module has its own story.
        options.log_severity_level = 3
        self._session = ort.InferenceSession(
            str(graph_path(root)), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = frozenset(item.name for item in self._session.get_inputs())

    @property
    def tokenizer(self) -> _TokenizerAdapter:
        return self._tokenizer

    def get_embedding_dimension(self) -> int:
        return self._dimension

    def encode(
        self,
        sentences: Union[str, Sequence[str]],
        batch_size: int = _DEFAULT_BATCH_SIZE,
        show_progress_bar: bool = False,
        convert_to_numpy: bool = True,
        normalize_embeddings: bool = True,
        **kwargs: Any,
    ) -> np.ndarray:
        """Embed ``sentences`` the way ``SentenceTransformer.encode`` does.

        Keyword arguments beyond ``batch_size``/``normalize_embeddings`` are
        accepted for signature compatibility and ignored: this backend only
        produces numpy arrays and reports no progress (the caller owns both).
        """
        del show_progress_bar, convert_to_numpy, kwargs
        import numpy as np

        single = isinstance(sentences, str)
        texts = [sentences] if single else list(sentences)
        if not texts:
            return np.empty((0, self._dimension), dtype=np.float32)

        step = max(1, batch_size)
        vectors = [
            self._encode_batch(texts[start : start + step], normalize_embeddings)
            for start in range(0, len(texts), step)
        ]
        stacked = np.vstack(vectors)
        return stacked[0] if single else stacked

    def _encode_batch(self, texts: Sequence[str], normalize: bool) -> np.ndarray:
        import numpy as np

        encodings = self._tokenizer.encode_batch(texts)
        width = max(len(encoding.ids) for encoding in encodings)
        input_ids = np.zeros((len(encodings), width), dtype=np.int64)
        attention = np.zeros((len(encodings), width), dtype=np.int64)
        token_types = np.zeros((len(encodings), width), dtype=np.int64)
        for row, encoding in enumerate(encodings):
            length = len(encoding.ids)
            input_ids[row, :length] = encoding.ids
            attention[row, :length] = encoding.attention_mask
            token_types[row, :length] = encoding.type_ids

        feeds = {"input_ids": input_ids, "attention_mask": attention}
        if "token_type_ids" in self._inputs:
            feeds["token_type_ids"] = token_types
        hidden = np.asarray(self._session.run(None, feeds)[0], dtype=np.float32)

        # Mean pooling over the attention mask, then L2 normalisation — the
        # pooling `1_Pooling/config.json` names for these MiniLM exports.
        mask = attention[..., None].astype(np.float32)
        pooled = (hidden * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1.0)
        if normalize:
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            pooled = pooled / np.maximum(norms, _NORM_EPSILON)
        return pooled.astype(np.float32, copy=False)


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _read_max_seq_length(root: Path) -> int:
    """The model's real token window, the value the chunkers size against."""
    for name in ("sentence_bert_config.json", "config.json"):
        value = _read_json(root / name).get("max_seq_length")
        if isinstance(value, int) and value > 0:
            return value
    return _MAX_SEQ_FALLBACK


def _read_dimension(root: Path) -> int:
    value = _read_json(root / "config.json").get("hidden_size")
    if isinstance(value, int) and value > 0:
        return value
    return _DIMENSION_FALLBACK
