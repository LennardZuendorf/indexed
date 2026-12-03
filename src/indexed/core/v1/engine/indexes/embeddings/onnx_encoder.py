"""Query-time text encoding that never imports ``torch``.

``indexed search`` is a one-shot process: it imports the embedding stack, runs
**one** forward pass over the query, and exits. Importing
``sentence_transformers`` for that costs 2.4-6.4 s (torch + transformers +
sklearn + accelerate) against ~0.5 s of real work, so a user typing one query
waits seconds for a tenth of a second of compute
(``docs/spec/eval/search-latency-2026-12-02.md``).

The model repository already publishes the same weights as an ONNX graph
(``onnx/model.onnx``). Running that graph needs ``onnxruntime`` +
``tokenizers`` + ``numpy``, which import in ~0.09 s together, and the resulting
vectors are the torch vectors to float32 precision (max absolute difference
1.5e-7 over a sample; cosine 1.0), so ranking is unchanged.

This module owns the torch-free path only: which snapshot supports it
(:func:`find_onnx_snapshot`), and the encoder (:class:`OnnxTextEncoder`) that
mirrors the ``SentenceTransformer`` surface ``SentenceEmbedder`` relies on —
``max_seq_length``, ``tokenizer``, ``encode``, ``get_embedding_dimension``.
Heavy imports (onnxruntime, tokenizers, numpy) stay inside the constructor so
importing this module is free.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

#: Fallback window when the snapshot ships no ``sentence_bert_config.json``.
DEFAULT_MAX_SEQ_LENGTH = 256

#: Where a snapshot keeps its ONNX graph, most specific first.
_ONNX_CANDIDATES = ("onnx/model.onnx", "model.onnx")

#: Modules a snapshot may list and still be reproduced here. Anything else
#: (``Dense``, ``WeightedLayerPooling``, a non-mean pooler) changes the vector,
#: so the caller must fall back to the torch pipeline rather than guess.
_SUPPORTED_MODULES = {
    "sentence_transformers.models.Transformer",
    "sentence_transformers.models.Pooling",
    "sentence_transformers.models.Normalize",
}

#: The query path embeds one string at a time; batch only the shim's callers.
DEFAULT_BATCH_SIZE = 32


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _module_types(snapshot: Path) -> list[str] | None:
    """The module pipeline the snapshot declares, or ``None`` if unknown."""
    entries = _read_json(snapshot / "modules.json")
    if not isinstance(entries, list):
        return None
    types: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        name = entry.get("type")
        if not isinstance(name, str):
            return None
        types.append(name)
    return types


def _pooling_is_mean_tokens(snapshot: Path) -> bool:
    """True when the snapshot's pooler is exactly mean-over-tokens.

    The ONNX graph stops at ``last_hidden_state``, so this module reproduces
    every module after it. Only mean pooling is implemented; a CLS or max
    pooler would silently produce different vectors.
    """
    config = _read_json(snapshot / "1_Pooling" / "config.json")
    if not isinstance(config, dict):
        return False
    return bool(config.get("pooling_mode_mean_tokens")) and not any(
        config.get(key)
        for key in (
            "pooling_mode_cls_token",
            "pooling_mode_max_tokens",
            "pooling_mode_mean_sqrt_len_tokens",
        )
    )


def find_onnx_snapshot(snapshot: str | Path) -> Path | None:
    """Return the ONNX graph for ``snapshot`` when this module can serve it.

    ``None`` — meaning "use torch" — when the snapshot has no ONNX export, or
    when its pipeline contains a module this encoder cannot reproduce. The
    answer is a file check plus two small JSON reads, so the search path can
    ask it before deciding whether to import the framework.
    """
    snapshot = Path(snapshot)
    model_file = next(
        (snapshot / name for name in _ONNX_CANDIDATES if (snapshot / name).is_file()),
        None,
    )
    if model_file is None:
        return None
    types = _module_types(snapshot)
    if types is None or not set(types) <= _SUPPORTED_MODULES:
        logger.debug("ONNX export skipped: unsupported module pipeline %s", types)
        return None
    if "sentence_transformers.models.Pooling" in types and not _pooling_is_mean_tokens(
        snapshot
    ):
        logger.debug("ONNX export skipped: pooling is not mean-over-tokens")
        return None
    return model_file


def _max_seq_length(snapshot: Path) -> int:
    config = _read_json(snapshot / "sentence_bert_config.json")
    if isinstance(config, dict):
        length = config.get("max_seq_length")
        if isinstance(length, int) and length > 0:
            return length
    return DEFAULT_MAX_SEQ_LENGTH


def _embedding_dimension(snapshot: Path, output_shape: Sequence[Any]) -> int:
    """Prefer the graph's own last axis; fall back to the pooler config."""
    last = output_shape[-1] if output_shape else None
    if isinstance(last, int) and last > 0:
        return last
    config = _read_json(snapshot / "1_Pooling" / "config.json")
    if isinstance(config, dict):
        dim = config.get("word_embedding_dimension")
        if isinstance(dim, int) and dim > 0:
            return dim
    raise ValueError(f"cannot determine embedding dimension for {snapshot}")


class _TokenizerShim:
    """The slice of a HF fast tokenizer this project uses.

    ``SentenceEmbedder`` counts tokens with ``encode(..., add_special_tokens=
    False)`` and decodes windows with ``decode``. The ``tokenizers`` objects
    return an ``Encoding`` from ``encode``, so the shim unwraps it instead of
    teaching every caller a second tokenizer API.
    """

    def __init__(self, tokenizer: Any) -> None:
        self._tokenizer = tokenizer

    def encode(self, text: str, add_special_tokens: bool = True) -> list[int]:
        return self._tokenizer.encode(text, add_special_tokens=add_special_tokens).ids

    def decode(self, token_ids: Sequence[int]) -> str:
        return self._tokenizer.decode(list(token_ids))

    def reset_sequence_settings(self) -> None:
        """Drop the padding/truncation a saved tokenizer.json configured.

        ``Tokenizer.from_file`` restores them, so a tokenizer saved with
        ``padding: {length: 128}`` would report 128 tokens for every string —
        the exact signal the over-window guard reads.
        """
        self._tokenizer.no_padding()
        self._tokenizer.no_truncation()


class OnnxTextEncoder:
    """``SentenceTransformer``-compatible encoder backed by onnxruntime.

    Only the surface ``SentenceEmbedder`` uses is implemented, and only for
    mean-pooled + normalized sentence-transformers models (which is what the
    default model is).
    """

    def __init__(self, snapshot: str | Path) -> None:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.snapshot = Path(snapshot)
        model_file = find_onnx_snapshot(self.snapshot)
        if model_file is None:
            raise ValueError(f"no usable ONNX export in {self.snapshot}")

        tokenizer_file = self.snapshot / "tokenizer.json"
        if not tokenizer_file.is_file():
            raise ValueError(f"no tokenizer.json in {self.snapshot}")

        # Two handles on one file: `self._tokenizer` counts tokens untruncated
        # (bug A4's over-window detection depends on seeing the real length),
        # `self._encode_tokenizer` truncates the way SentenceTransformer does.
        # `from_file` restores the padding/truncation the JSON was saved with
        # (this model's tokenizer pads to a fixed width), so both must be
        # reset explicitly or every count comes back padded.
        self._tokenizer = _TokenizerShim(Tokenizer.from_file(str(tokenizer_file)))
        self._tokenizer.reset_sequence_settings()
        self._encode_tokenizer = Tokenizer.from_file(str(tokenizer_file))
        self._max_seq_length = _max_seq_length(self.snapshot)
        self._encode_tokenizer.enable_truncation(max_length=self._max_seq_length)
        self._encode_tokenizer.no_padding()

        # Plain defaults: ORT's own thread pool answers one query faster than a
        # single thread (measured on this 4-vCPU box: 10.9 ms at seq-len 11
        # against 34.4 ms with intra_op_num_threads=1), and the session load the
        # pool adds is ~40 ms of a ~600 ms command.
        self._session = ort.InferenceSession(
            str(model_file),
            providers=["CPUExecutionProvider"],
        )
        self._np = np
        self._input_names = {i.name for i in self._session.get_inputs()}
        self._dimension = _embedding_dimension(
            self.snapshot, self._session.get_outputs()[0].shape
        )

    # -- SentenceTransformer surface -------------------------------------

    @property
    def max_seq_length(self) -> int:
        return self._max_seq_length

    @property
    def tokenizer(self) -> _TokenizerShim:
        return self._tokenizer

    def get_embedding_dimension(self) -> int:
        return self._dimension

    @property
    def embedding_dimension(self) -> int:
        return self._dimension

    def encode(
        self,
        sentences: str | Sequence[str],
        batch_size: int = DEFAULT_BATCH_SIZE,
        show_progress_bar: bool = False,  # noqa: ARG002 - SentenceTransformer API
        convert_to_numpy: bool = True,  # noqa: ARG002 - SentenceTransformer API
        **_: Any,
    ) -> Any:
        """Embed ``sentences``; a single string returns a 1-D vector.

        Matches ``SentenceTransformer.encode`` for this pipeline: mean pooling
        over the attention mask, then L2 normalization.
        """
        single = isinstance(sentences, str)
        texts = [sentences] if single else list(sentences)
        if not texts:
            return self._np.empty((0, self._dimension), dtype=self._np.float32)

        vectors = self._np.vstack(
            [
                self._encode_batch(texts[i : i + batch_size])
                for i in range(0, len(texts), batch_size)
            ]
        )
        return vectors[0] if single else vectors

    # -- internals -------------------------------------------------------

    def _encode_batch(self, texts: Sequence[str]) -> Any:
        np = self._np
        encodings = self._encode_tokenizer.encode_batch(list(texts))
        width = max(len(enc.ids) for enc in encodings)
        input_ids = np.zeros((len(texts), width), dtype=np.int64)
        attention_mask = np.zeros((len(texts), width), dtype=np.int64)
        for row, enc in enumerate(encodings):
            length = len(enc.ids)
            input_ids[row, :length] = enc.ids
            attention_mask[row, :length] = enc.attention_mask

        feeds: dict[str, Any] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.zeros_like(input_ids)
        token_embeddings: Any = self._session.run(None, feeds)[0]

        mask = attention_mask[..., None].astype(np.float32)
        summed = (token_embeddings * mask).sum(axis=1)
        counts = np.clip(mask.sum(axis=1), 1e-9, None)
        pooled = summed / counts
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        return (pooled / np.clip(norms, 1e-12, None)).astype(np.float32)


def load_onnx_encoder(snapshot: str | Path) -> OnnxTextEncoder | None:
    """Build the torch-free encoder, or ``None`` when the snapshot cannot serve it.

    Never raises: a missing or unreadable ONNX artifact is a reason to use the
    torch pipeline, not to fail a search.
    """
    try:
        return OnnxTextEncoder(snapshot)
    except Exception as exc:  # noqa: BLE001 - any failure means "use torch"
        logger.debug("ONNX encoder unavailable for %s: %s", snapshot, exc)
        return None
