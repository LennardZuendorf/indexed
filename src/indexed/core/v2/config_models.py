"""Config models for core.v2 components (core-v2/2a, +2/6 rerank).

Pure pydantic — no LlamaIndex import. tech.md §"Config" defines
``[core.v2.embedding]``, ``[core.v2.search]`` and ``[core.v2.rerank]``: there is
intentionally NO ``[core.v2.storage]`` model (the manifest's ``vectorStore``
field is the seam — a config knob arrives with the second store, no phantom
generality). ``[core.v2.rerank]`` is disabled by default (R10): when off, no
``SentenceTransformerRerank``/``CrossEncoder`` is imported or loaded — enabling
it downloads the cross-encoder model on first use (opt-in, unlike the
default-local embedding path).
"""

from typing import Literal

from pydantic import BaseModel, Field


class CoreV2EmbeddingConfig(BaseModel):
    """Embedding configuration for core.v2 — 1:1 parity with v1's model."""

    model_name: str = Field(
        default="sentence-transformers/all-MiniLM-L6-v2",
        description="HuggingFace model name for embeddings (matches v1)",
    )
    batch_size: int = Field(
        default=32, ge=1, description="Batch size for embedding generation"
    )


class CoreV2SearchConfig(BaseModel):
    """Search configuration for core.v2."""

    max_docs: int = Field(default=10, ge=1, description="Maximum documents to return")
    score_threshold: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Minimum cosine similarity to keep a result; 0 disables",
    )
    max_chunks: int | None = Field(
        default=30, ge=1, description="Maximum chunks to return"
    )
    include_full_text: bool = Field(
        default=False, description="Include full document text in results"
    )
    include_all_chunks: bool = Field(
        default=False, description="Include all document chunks"
    )
    include_matched_chunks: bool = Field(
        default=True,
        description="Include matched chunk content (required for LLM usage)",
    )
    min_relevance: float = Field(
        default=0.45,
        ge=0.0,
        le=1.0,
        description=(
            "Minimum unified relevance (0-1) for a hit to be kept; 0 disables. "
            "Applies to CLI and MCP; the default is measured on a "
            "real corpus, not the M2 golden set's frozen abstention floor"
        ),
    )
    git_provenance: bool = Field(
        default=False,
        description=(
            "Attach the last-touching commit/author to results (files collections only)"
        ),
    )
    git_line_blame: bool = Field(
        default=False,
        description=(
            "Attribute each matched chunk to the commit that last touched its "
            "lines (files collections only; code files record line spans)"
        ),
    )
    git_rerank: bool = Field(
        default=False,
        description=(
            "Re-rank results by git signals: recency, churn and optional author "
            "ownership (files collections only; query-time, nothing persisted)"
        ),
    )
    git_rerank_recency_weight: float = Field(
        default=0.10,
        ge=0.0,
        le=1.0,
        description=(
            "Score bonus for a recently touched chunk: full weight when touched "
            "now, half after the decay half-life"
        ),
    )
    git_rerank_churn_weight: float = Field(
        default=0.05,
        ge=0.0,
        le=1.0,
        description=(
            "Score bonus for a chunk in a frequently committed file (hotspot), "
            "scaled to the churn window's commit count"
        ),
    )
    git_rerank_author: str | None = Field(
        default=None,
        description=(
            "Prefer chunks last touched by this author (name or email substring); "
            "unset disables ownership weighting"
        ),
    )
    git_rerank_author_weight: float = Field(
        default=0.05,
        ge=0.0,
        le=1.0,
        description="Score bonus when the chunk's newest touch matches git_rerank_author",
    )


class CoreV2RankingConfig(BaseModel):
    """How a v2 search turns candidates into one cross-source rank order.

    ``dense`` (the pre-#205 behaviour) orders by cosine alone. ``hybrid`` adds a
    BM25 lexical retriever over the same scope's chunks and fuses the two ranked
    lists (see :mod:`indexed.core.v2.lexical`). The default is ``hybrid``
    because the M2 four-variant benchmark measured it at least as good on MRR as
    the strongest baseline, an order of magnitude cheaper than reranking, and
    with no unanswerable leak — the rule and the numbers are in
    ``docs/spec/eval/m2-ranking.md``.
    """

    mode: Literal["dense", "hybrid"] = Field(
        default="hybrid",
        description="Cross-source rank order: cosine only (dense) or dense+BM25 fusion (hybrid)",
    )


class CoreV2RerankConfig(BaseModel):
    """Optional reranking configuration for core.v2 (R10) — off by default.

    When ``enabled`` is False the search path constructs no
    ``SentenceTransformerRerank`` and imports no ``CrossEncoder`` (zero cost).
    When True, the cross-encoder ``model`` reranks the retrieved nodes and keeps
    the ``top_n`` best.
    """

    enabled: bool = Field(
        default=False,
        description="Enable cross-encoder reranking of v2 search results",
    )
    model: str = Field(
        default="cross-encoder/ms-marco-MiniLM-L-6-v2",
        description="Cross-encoder model for reranking (downloaded on first use)",
    )
    top_n: int = Field(
        default=10, ge=1, description="Number of top results to keep after reranking"
    )


__all__ = [
    "CoreV2EmbeddingConfig",
    "CoreV2RankingConfig",
    "CoreV2RerankConfig",
    "CoreV2SearchConfig",
]
