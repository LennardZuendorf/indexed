"""Native HuggingFaceEmbedding factory + dimension probe for core.v2 (core-v2/2b).

The embed model built here is injected EXPLICITLY everywhere (ingestion /
retrieval pass it per call) — LlamaIndex's ``Settings`` global is never read or
written (tech.md "No global state").

Laziness (tech.md): ``llama_index.embeddings.huggingface`` imports torch and
sentence-transformers at module top, so the integration import lives INSIDE
``build_embed_model``; importing this module stays cheap (keeps ``indexed
--help`` <1s). Only a ``TYPE_CHECKING`` import of the typed ``BaseEmbedding``
base (from the ``py.typed`` core package) sits at module level, for annotations.

Offline / shared-cache handling (R8/R12 — the landmine): the integration
defaults ``cache_folder`` to LlamaIndex's OWN cache dir
(``~/.cache/llama_index``), NOT the HuggingFace hub cache used by Indexed's model preparation command — so left to its default it MISSES the cached model and hits
the network (empirically verified: it then re-creates a raw mean-pooling model
and attempts a download). We therefore always pass ``cache_folder`` = the HF
hub cache (the same cache used by the setup command), and add
``local_files_only=True`` when the model is already cached so no etag/revision
network probe fires. Proven by a socket-guarded test: a cached model loads and
embeds with zero outbound connections.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Sequence

from indexed.core.model_acquisition import (
    ONNX_FETCHED,
    acquire_with_retry,
    fetch_onnx_export,
    local_load_error,
    offline_declared,
)
from indexed.core.model_cache import (
    _get_hf_cache_dir as _hf_hub_cache_dir,
    _model_repo_id,
    _select_cached_snapshot,
    describe_cache_state as _cache_state,
    is_model_cached as _is_model_cached,
)
from indexed.utils.logger import enforce_third_party_policy
from indexed.utils.onnx_embedding import pipeline_check

if TYPE_CHECKING:
    from llama_index.core.base.embeddings.base import BaseEmbedding
    from llama_index.core.schema import BaseNode

    from indexed.core.v2.config_models import CoreV2EmbeddingConfig

logger = logging.getLogger(__name__)

# One short string embedded once to discover the vector dimension at create
# time — LlamaIndex exposes no dimension API (tech.md "Dimension discovery").
PROBE_STRING = "probe"


def _active_snapshot(model_name: str) -> Path | None:
    """Locate the active snapshot even when only ONNX files are cached."""
    return _select_cached_snapshot(model_name, require_weights=False)


def _build_onnx_embed_model(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding | None":
    """The torch-free embedder when the cached snapshot ships a usable export.

    A cache that predates the export (or one populated by older Indexed releases)
    keeps the torch backend forever without help, so the miss path tops up the
    export alone before choosing — best-effort, single attempt, never raising
    (see ``fetch_onnx_export``). A repository that publishes none, or a host
    that cannot reach the Hub, still gets a working torch model, named at
    WARNING so the slow path is never invisible.

    Two cases keep torch on purpose: a pipeline the export does not reproduce
    exactly (``onnx_embedding.pipeline_check`` — weighted-mean pooling, a GELU or
    residual head, a head published only as ``pytorch_model.bin``) and a graph
    that will not load (one forced re-fetch first, since an interrupted export is
    invisible to local checks). A Dense head is reproduced in numpy.
    """
    snapshot = _active_snapshot(config.model_name)
    if snapshot is None:
        logger.warning(
            f"torch backend: no ONNX export for '{config.model_name}' in this "
            f"cache (no snapshot); run 'indexed init' to fetch the export."
        )
        return None

    compatible, reason = pipeline_check(snapshot)
    if not compatible:
        logger.warning(
            f"torch backend: '{config.model_name}' is not ONNX-compatible "
            f"({reason}); the ONNX backend would change its vectors."
        )
        return None

    graph = snapshot / "onnx" / "model.onnx"
    if not graph.is_file():
        top_up = fetch_onnx_export(
            snapshot,
            model_name=config.model_name,
            repo_id=_model_repo_id(config.model_name),
        )
        if not graph.is_file():
            logger.warning(
                f"torch backend: no ONNX export for '{config.model_name}' in this "
                f"cache (top-up {top_up}); run 'indexed init' to fetch the export."
            )
            return None

    from indexed.core.v2.embedding.onnx import OnnxSnapshotEmbedding

    def load() -> "BaseEmbedding":
        return OnnxSnapshotEmbedding(
            snapshot, config.model_name, embed_batch_size=config.batch_size
        )

    try:
        return load()
    except Exception as exc:  # noqa: BLE001 — any load fault falls back to torch
        repaired = fetch_onnx_export(
            snapshot,
            model_name=config.model_name,
            repo_id=_model_repo_id(config.model_name),
            repair=True,
        )
        if repaired == ONNX_FETCHED:
            try:
                return load()
            except Exception:  # noqa: BLE001 - the retry was the last chance
                pass
        logger.warning(
            f"ONNX backend for '{config.model_name}' failed to load ({exc}); "
            f"using the torch backend."
        )
        return None


def build_embed_model(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    """Build the native embedding for ``config`` (v1's model, 1:1 vectors).

    ``model_name`` is passed EXPLICITLY (the integration's own default is a
    different model); ``normalize=True`` matches v1's unit-normalized vectors;
    ``cache_folder`` is pinned to the shared HF hub cache. See the module
    docstring for the offline/shared-cache handling.

    The ONNX export is preferred when the cached snapshot ships one: it is the
    same embedding (1.8e-7 max abs difference) without importing torch, which
    is the whole cost of a cold CLI search. A missing export is INFO (the
    ordinary case for a repo that publishes none); an export that will not
    load is WARNING with its exception — never a silent optimisation attempt.
    """
    if config.provider != "local":
        from indexed.core.v2.embedding.providers import build_remote

        return build_remote(config)

    cache_dir = _hf_hub_cache_dir()
    cached = _is_model_cached(config.model_name)

    if cached:
        onnx_embed = _build_onnx_embed_model(config)
        if onnx_embed is not None:
            return onnx_embed

    # Function-local: importing the integration pulls torch +
    # sentence-transformers in at module top (tech.md laziness contract).
    from llama_index.embeddings.huggingface import HuggingFaceEmbedding

    # That import pulls transformers + huggingface_hub, which reconfigure their
    # own loggers at import time — re-assert the policy before any request (#211).
    enforce_third_party_policy("huggingface_hub")

    # ``local_files_only`` is forwarded (via the integration's ``**model_kwargs``)
    # to SentenceTransformer. Cached → ``True`` forbids the etag/revision network
    # probe (offline, R8/R12). Not cached → ``False`` (the default) lets a first
    # run download into the shared cache. Passing the bool unconditionally is
    # equivalent to conditionally omitting it and keeps ty's kwargs check clean.
    def _build() -> "BaseEmbedding":
        return HuggingFaceEmbedding(
            model_name=config.model_name,
            embed_batch_size=config.batch_size,
            normalize=True,
            cache_folder=str(cache_dir),
            local_files_only=cached,
        )

    if cached:
        try:
            return _build()
        except (OSError, ValueError) as exc:
            # Cached yet unloadable is a corrupt/incomplete snapshot, not a
            # connectivity problem — remedy is a forced re-download.
            raise local_load_error(
                exc,
                model_name=config.model_name,
                cache_dir=cache_dir,
                cache_state=_cache_state(config.model_name),
            ) from exc

    # Said once, ahead of the retries, so a long first run does not look hung.
    if not offline_declared():
        logger.warning(f"Downloading embedding model {config.model_name} (first use)…")

    # Not cached: a first run downloads, bounded + categorized so an
    # unreachable Hub or a gated/missing repo yields ONE actionable error
    # instead of transformers' misleading "no file named pytorch_model.bin".
    model = acquire_with_retry(
        _build,
        model_name=config.model_name,
        action="download",
        cache_dir=cache_dir,
        cache_state=lambda: _cache_state(config.model_name),
    )
    # That download is transformers' file set, which carries no ONNX export, so
    # without this a first `create` would leave every later search on the torch
    # backend. Fetch the export now: this command already waits for a model, and
    # the next process is a search that must not (#t_5ee25884).
    snapshot = _active_snapshot(config.model_name)
    if snapshot is not None:
        fetch_onnx_export(
            snapshot,
            model_name=config.model_name,
            repo_id=_model_repo_id(config.model_name),
        )
    return model


def probe_dimension(embed_model: "BaseEmbedding") -> int:
    """Return the embedding dimension by embedding one probe string.

    Recorded as ``engine.embedding.dimension`` at create time by core-v2/2c
    (384 for the default all-MiniLM-L6-v2 model).
    """
    return len(embed_model.get_text_embedding(PROBE_STRING))


def embed_content_only(
    nodes: "Sequence[BaseNode]", embed_model: "BaseEmbedding"
) -> None:
    """Embed ``nodes`` from chunk content, not their path-prefixed text.

    v2's ``TextNode.text`` is the persisted chunk and the product payload
    (``text``/``allChunks``/matched-chunk ``indexedData``), so the leading
    source path cannot be stripped there. Instead the content-only string
    (``utils.provenance.embedding_text``) is embedded here and written onto
    ``node.embedding``; ``indices.utils.embed_nodes`` embeds only nodes whose
    ``embedding is None``, so the index keeps this vector and the payload stays
    byte-identical. Same bargain v1 struck at its embed call (#397 follow-up;
    #403 for v2).
    """
    from indexed.utils.provenance import embedding_text

    pending = [node for node in nodes if node.embedding is None]
    if not pending:
        return
    texts = [
        embedding_text(node.get_content(), node.metadata or {}) for node in pending
    ]
    embeddings = embed_model.get_text_embedding_batch(texts)
    for node, embedding in zip(pending, embeddings):
        node.embedding = embedding


__all__ = [
    "PROBE_STRING",
    "build_embed_model",
    "embed_content_only",
    "probe_dimension",
]
