"""Torch-free ONNX embedding backend, shared by both engines.

A CLI search is one process per invocation, so it pays its embedding backend's
import on every query. `sentence_transformers` (and LlamaIndex's
`HuggingFaceEmbedding`) imports torch plus torchvision, scipy, sympy and pandas:
2.3 s of import with a warm page cache and up to 34 s cold, against ~100 ms of
actual search. The same MiniLM graph exported to ONNX runs on onnxruntime +
tokenizers + numpy, which import in 63 ms, and reproduces the torch vectors to
1.8e-7 max abs difference (cosine 1.0000001 on all-MiniLM-L6-v2) — a drop-in
backend, not a new embedding space.

The export carries the Transformer only. What runs after it — pooling strategy,
a `Dense` projection head, normalisation — is whatever the repository's own
`modules.json` declares, so this module reproduces those modules in numpy
instead of assuming mean pooling. A `Dense` head changes both the width
(distiluse: 768→512) and the space, and refusing the export for such a model
leaves it paying the 2.3 s torch import on every search forever. Anything the
runtime cannot reproduce exactly (weighted-mean/last-token pooling, a residual
or GELU head, a head published only as a torch checkpoint) is refused instead
of approximated, so a model is either on the fast backend with the torch
vectors, or on torch.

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
# sentence-transformers clamps the pooling denominator to this (Pooling._forward_padded).
_MASK_CLAMP = 1e-9

#: Legacy pooling flags → mode name, in the order sentence-transformers
#: concatenates them (its `_LEGACY_POOLING_MODE_KWARGS`, sentence_transformers 6.3).
_POOLING_KEYS = (
    ("pooling_mode_cls_token", "cls"),
    ("pooling_mode_max_tokens", "max"),
    ("pooling_mode_mean_tokens", "mean"),
    ("pooling_mode_mean_sqrt_len_tokens", "mean_sqrt_len_tokens"),
    ("pooling_mode_weightedmean_tokens", "weightedmean"),
    ("pooling_mode_lasttoken", "lasttoken"),
)
#: Strategies this runtime reproduces. `weightedmean` needs per-position weights
#: under prompt/padding bookkeeping and `lasttoken` is a 6.x mode; neither earns
#: an approximation.
_SUPPORTED_POOLING = frozenset({"cls", "max", "mean", "mean_sqrt_len_tokens"})

#: The only pipeline order a sentence-transformers repository can have here:
#: pool, then project, then normalise. Anything else is refused, never reordered.
_MODULE_ORDER = {"Pooling": 0, "Dense": 1, "Normalize": 2}

#: Dense activations reproduced exactly in numpy, by lowercased class name.
_ACTIVATIONS = frozenset({"identity", "tanh", "relu", "sigmoid"})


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


def _activation_key(name: str) -> str:
    """The bare class name of a configured activation (`torch...Tanh` → `tanh`)."""
    return name.rsplit(".", 1)[-1].lower()


def _activate(key: str, values: "np.ndarray") -> "np.ndarray":
    """Apply a validated activation name; an unknown one is a programming error."""
    import numpy as np

    if key == "identity":
        return values
    if key == "tanh":
        return np.tanh(values)
    if key == "relu":
        return np.maximum(values, 0.0)
    if key == "sigmoid":
        return 1.0 / (1.0 + np.exp(-values))
    raise ValueError(f"unsupported activation {key!r}")


class _Pooling:
    """One ``Pooling`` module: its modes, concatenated in the model's order."""

    def __init__(self, modes: tuple[str, ...], width: int) -> None:
        self.modes = modes
        self.width = width
        self.dimension = width * len(modes)

    def apply(self, hidden: "np.ndarray", attention: "np.ndarray") -> "np.ndarray":
        import numpy as np

        mask = attention[..., None].astype(np.float32)
        pieces: list[np.ndarray] = []
        for mode in self.modes:
            if mode == "cls":
                # The first attended token, not column 0: left padding would
                # otherwise pool a pad embedding.
                first = attention.astype(np.int64).argmax(axis=1)
                pieces.append(hidden[np.arange(hidden.shape[0]), first])
            elif mode == "max":
                pieces.append(np.where(mask > 0, hidden, -np.inf).max(axis=1))
            else:
                total = (hidden * mask).sum(axis=1)
                denominator = np.maximum(mask.sum(axis=1), _MASK_CLAMP)
                if mode == "mean_sqrt_len_tokens":
                    denominator = np.sqrt(denominator)
                pieces.append(total / denominator)
        if len(pieces) == 1:
            return pieces[0]
        return np.concatenate(pieces, axis=1)


class _Dense:
    """One ``Dense`` module: a linear projection plus its activation."""

    def __init__(
        self,
        weights: Path,
        in_features: int,
        out_features: int,
        bias: bool,
        activation: str,
    ) -> None:
        self.weights = weights
        self.in_features = in_features
        self.dimension = out_features
        self._bias = bias
        self._activation = activation
        self._loaded: tuple[np.ndarray, np.ndarray | None] | None = None

    def apply(self, values: "np.ndarray", attention: "np.ndarray") -> "np.ndarray":
        del attention
        weight, bias = self._tensors()
        projected = values @ weight.T
        if bias is not None:
            projected = projected + bias
        return _activate(self._activation, projected)

    def _tensors(self) -> tuple["np.ndarray", "np.ndarray | None"]:
        """The head, read once on first use — `pipeline_check` only reads shapes."""
        if self._loaded is None:
            from safetensors.numpy import load_file

            weights = load_file(str(self.weights))
            bias = weights.get("linear.bias") if self._bias else None
            self._loaded = (weights["linear.weight"], bias)
        return self._loaded


class _Normalize:
    """The ``Normalize`` module: L2 to unit length, as sentence-transformers does."""

    dimension: int | None = None

    def apply(self, values: "np.ndarray", attention: "np.ndarray") -> "np.ndarray":
        import numpy as np

        del attention
        norms = np.linalg.norm(values, axis=1, keepdims=True)
        return values / np.maximum(norms, _NORM_EPSILON)


class _Pipeline:
    """The modules a repository declares, as numpy transforms over the graph."""

    def __init__(self, steps: Sequence[Any], dimension: int) -> None:
        self.steps = tuple(steps)
        self.dimension = dimension
        self.normalizes = any(isinstance(step, _Normalize) for step in self.steps)

    def apply(
        self, hidden: "np.ndarray", attention: "np.ndarray", normalize: bool
    ) -> "np.ndarray":
        import numpy as np

        values = hidden
        for step in self.steps:
            values = step.apply(values, attention)
        if normalize and not self.normalizes:  # ST's encode(normalize_embeddings=True)
            values = _Normalize().apply(values, attention)
        return values.astype(np.float32, copy=False)


class OnnxEmbeddingModel:
    """An embedding model loaded from a HuggingFace snapshot's ONNX export."""

    def __init__(self, snapshot: str | Path) -> None:
        import onnxruntime as ort

        root = Path(snapshot)
        self.max_seq_length = _read_max_seq_length(root)
        pipeline, reason = _build_pipeline(root)
        if pipeline is None:
            raise ValueError(f"pipeline not reproducible on ONNX: {reason}")
        self._pipeline = pipeline
        self._dimension = pipeline.dimension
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
        normalize_embeddings: bool = False,
        **kwargs: Any,
    ) -> np.ndarray:
        """Embed ``sentences`` the way ``SentenceTransformer.encode`` does.

        ``normalize_embeddings`` defaults to ``False`` exactly as ST's own
        ``encode`` does: a repository that ships a ``Normalize`` module is
        normalised by its pipeline either way, and one that does not (distiluse)
        must not be normalised behind the caller's back. Callers that configure
        normalisation explicitly — core.v2's ``HuggingFaceEmbedding(normalize=
        True)`` — pass it.

        Other keyword arguments are accepted for signature compatibility and
        ignored: this backend only produces numpy arrays and reports no progress
        (the caller owns both).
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
        return self._pipeline.apply(hidden, attention, normalize)


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _pooling_modes(config: dict) -> tuple[str, ...]:
    """The pooling modes a `1_Pooling/config.json` activates, in ST's order."""
    declared = config.get("pooling_mode")
    if isinstance(declared, str):
        return (declared,)
    if isinstance(declared, list) and declared:
        return tuple(str(mode) for mode in declared)
    active = tuple(mode for key, mode in _POOLING_KEYS if config.get(key))
    # A config naming no mode at all pools by mean, as ST's own legacy-key
    # conversion does.
    return active or ("mean",)


def _pooling_step(root: Path, path: str) -> tuple[_Pooling | None, str]:
    config = _read_json(root / path / "config.json")
    modes = _pooling_modes(config)
    unsupported = [mode for mode in modes if mode not in _SUPPORTED_POOLING]
    if unsupported:
        return None, f"'{path}' pools with {unsupported[0]}"
    if config.get("include_prompt") is False:
        return None, f"'{path}' excludes the prompt from pooling"
    width = config.get("word_embedding_dimension") or config.get("embedding_dimension")
    if not isinstance(width, int) or width <= 0:
        # A config without the width (hand-written, pre-2.x) still pools; only
        # the reported dimension needs it, so fall back to the graph's width.
        width = _read_dimension(root)
    return _Pooling(modes, width), ""


def _safetensors_shape(path: Path, name: str) -> tuple[int, ...] | None:
    """A tensor's shape from a safetensors header, without reading its data."""
    try:
        from safetensors import safe_open

        with safe_open(str(path), framework="numpy") as handle:
            if name not in handle.keys():
                return None
            return tuple(int(size) for size in handle.get_slice(name).get_shape())
    except Exception:  # noqa: BLE001 — an unreadable head is a refusal, not a crash
        return None


def _dense_step(root: Path, path: str) -> tuple[_Dense | None, str]:
    config = _read_json(root / path / "config.json")
    in_features = config.get("in_features")
    out_features = config.get("out_features")
    if (
        not isinstance(in_features, int)
        or not isinstance(out_features, int)
        or in_features <= 0
        or out_features <= 0
    ):
        return None, f"'{path}' does not declare its shapes"
    if config.get("use_residual"):
        return None, f"'{path}' adds a residual connection"
    input_name = str(config.get("module_input_name") or "sentence_embedding")
    if input_name != "sentence_embedding":
        return None, f"'{path}' projects '{input_name}', not the pooled embedding"
    activation = _activation_key(str(config.get("activation_function") or "Tanh"))
    if activation not in _ACTIVATIONS:
        return None, f"'{path}' activates with {config.get('activation_function')}"

    weights = root / path / "model.safetensors"
    if not weights.is_file():
        other = (
            "only a torch checkpoint"
            if (root / path / "pytorch_model.bin").is_file()
            else "no weights"
        )
        return None, f"'{path}' has {other} (needs model.safetensors)"
    bias = bool(config.get("bias", True))
    shape = _safetensors_shape(weights, "linear.weight")
    if shape != (out_features, in_features):
        return (
            None,
            f"'{path}' weights are {shape}, not ({out_features}, {in_features})",
        )
    if bias and _safetensors_shape(weights, "linear.bias") != (out_features,):
        return None, f"'{path}' declares a bias its weights do not carry"
    return _Dense(weights, in_features, out_features, bias, activation), ""


def _normalize_step(root: Path, path: str) -> tuple[_Normalize | None, str]:
    config = _read_json(root / path / "config.json")
    input_name = str(config.get("module_input_name") or "sentence_embedding")
    if input_name != "sentence_embedding":
        return None, f"'{path}' normalises '{input_name}', not the embedding"
    return _Normalize(), ""


_STEP_BUILDERS = {
    "Pooling": _pooling_step,
    "Dense": _dense_step,
    "Normalize": _normalize_step,
}


def _build_pipeline(root: Path) -> tuple[_Pipeline | None, str]:
    """The numpy pipeline ``root`` declares, or the reason it is not reproducible.

    A snapshot with no ``modules.json`` is not a sentence-transformers
    repository: the graph is the whole model, so mean pooling over it is the
    only reading available (the pre-existing behaviour, for the graph alone).
    """
    modules = _read_json(root / "modules.json")
    if not isinstance(modules, list):
        width = _read_dimension(root)
        return _Pipeline((_Pooling(("mean",), width),), width), ""

    steps: list[Any] = []
    dimension = _read_dimension(root)
    level = -1
    for entry in modules:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "").strip("/")
        kind = str(entry.get("type") or "").rsplit(".", 1)[-1]
        if not path:  # the root Transformer module: the graph itself
            continue
        placement = _MODULE_ORDER.get(kind)
        if placement is None:
            return None, f"'{path}' is a {kind or 'unknown'} module"
        if placement <= level:
            return None, f"'{path}' repeats a {kind} module out of pipeline order"
        level = placement
        step, reason = _STEP_BUILDERS[kind](root, path)
        if step is None:
            return None, reason
        if isinstance(step, _Dense):
            pooled = next((s for s in steps if isinstance(s, _Pooling)), None)
            if pooled is not None and step.in_features != pooled.dimension:
                return None, (
                    f"'{path}' expects {step.in_features} inputs but the pooling "
                    f"produces {pooled.dimension}"
                )
        steps.append(step)
        if isinstance(step, (_Pooling, _Dense)):
            dimension = step.dimension
    if not any(isinstance(step, _Pooling) for step in steps):
        # Normalising token rows is not an embedding; a registry with no pooling
        # step is not a sentence-transformers embedding pipeline at all.
        return None, "the registry declares no Pooling module"
    return _Pipeline(steps, dimension), ""


def pipeline_check(snapshot: str | Path) -> tuple[bool, str]:
    """Whether ``snapshot``'s pipeline is exactly what this runtime reproduces.

    Returns ``(True, "")`` when the export plus the module transforms behind it
    are a drop-in replacement for the torch pipeline, or ``(False, reason)``
    when the repository's own ``modules.json`` names something the runtime
    cannot reproduce exactly — a pooling strategy, a projection head, an
    activation or a weight format. A cache that already ran the torch pipeline
    must never be switched to a backend that would change its stored and query
    vectors (#t_5ee25884 review).
    """
    pipeline, reason = _build_pipeline(Path(snapshot))
    return pipeline is not None, reason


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
