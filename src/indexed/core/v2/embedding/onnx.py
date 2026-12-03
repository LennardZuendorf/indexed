"""Torch-free embedding model for core.v2.

`llama_index.embeddings.huggingface` imports torch and sentence-transformers at
module top — 3.7 s of import on this box, and a CLI search is one process per
invocation, so that import *is* the perceived latency of the product (card
t_8435cd02). This module is the same embedding behind LlamaIndex's
``BaseEmbedding`` contract, running on the snapshot's ONNX export instead
(imports in 63 ms; vectors match torch to 1.8e-7).

Imported from ``build_embed_model`` rather than at ``local.py``'s module scope:
``llama_index.core.base.embeddings.base`` alone costs ~0.5 s, and that file
promises a cheap import so ``indexed --help`` stays under a second.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from llama_index.core.base.embeddings.base import BaseEmbedding
from pydantic import PrivateAttr

from indexed.utils.onnx_embedding import OnnxEmbeddingModel

__all__ = ["OnnxSnapshotEmbedding"]

#: core.v2's torch path is ``HuggingFaceEmbedding(normalize=True)`` (see
#: ``local.py``), so the ONNX path must normalise too — for a repository with a
#: ``Normalize`` module the pipeline already did it, and for one without (a
#: Dense head) this is what keeps the two backends on the same vectors.
_NORMALIZE = True


class OnnxSnapshotEmbedding(BaseEmbedding):
    """A snapshot's ONNX export, served through LlamaIndex's embed contract."""

    _model: Any = PrivateAttr()

    def __init__(
        self,
        snapshot: str | Path,
        model_name: str,
        embed_batch_size: int = 32,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            model_name=model_name, embed_batch_size=embed_batch_size, **kwargs
        )
        self._model = OnnxEmbeddingModel(snapshot)

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._model.encode(query, normalize_embeddings=_NORMALIZE).tolist()

    async def _aget_query_embedding(self, query: str) -> list[float]:
        return self._get_query_embedding(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._model.encode(text, normalize_embeddings=_NORMALIZE).tolist()

    def _get_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        return self._model.encode(list(texts), normalize_embeddings=_NORMALIZE).tolist()
