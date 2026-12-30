"""Config models for core.v2 components (core-v2/2a, +2/6 rerank).

Pure pydantic — no LlamaIndex import. tech.md §"Config" defines
``[core.v2.embedding]``, ``[core.v2.search]`` and ``[core.v2.rerank]``: ``[core.v2.storage]``
picks the vector store of new collections. ``[core.v2.rerank]`` is disabled by default (R10): when off, no
``SentenceTransformerRerank``/``CrossEncoder`` is imported or loaded — enabling
it downloads the cross-encoder model on first use (opt-in, unlike the
default-local embedding path).
"""

import re
from typing import Any, Literal, Optional
from urllib.parse import parse_qs, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from indexed.config.trust import LOCAL_PROVIDERS
from indexed.protocols.results import EvidenceMode

DEFAULT_LOCAL_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def _no_secrets(values: Any) -> Any:
    """Keys and passwords come from the environment or `.env`, never from TOML."""
    if isinstance(values, dict):
        found = sorted({"api_key", "password", "token"} & values.keys())
        if found:
            raise ValueError(
                f"{', '.join(found)} must not be in config. Set it in the "
                "environment or .env."
            )
    return values


def _clean_url(url: Optional[str]) -> Optional[str]:
    if url is None:
        return None
    parts = urlsplit(url)
    if not parts.scheme or not parts.hostname:
        raise ValueError("url must include a scheme and a host")
    query = {k.lower() for k in parse_qs(parts.query)}
    # A bare user in an http(s) URL is a token; postgresql needs one.
    if (
        parts.password
        or (parts.username and parts.scheme.startswith("http"))
        or query & {"password", "api_key", "apikey", "key", "token", "secret"}
    ):
        raise ValueError(
            "url must not carry a password or key. Set it in the environment or .env."
        )
    return url.rstrip("/")


def _inconsistent(message: str) -> PydanticCustomError:
    """A clash between fields, which setting them one at a time passes through."""
    return PydanticCustomError("inconsistent", "{reason}", {"reason": message})


#: Provider-specific fields each one takes; ``!`` marks a required one.
_PROVIDER_FIELDS: dict[str, tuple[str, ...]] = {
    "openai": ("base_url",),
    "ollama": ("base_url",),
    "cohere": ("base_url",),
    "azure": ("base_url!", "deployment!", "api_version!"),
    "bedrock": ("region!",),
    "gemini": ("project", "location"),
}
_EVERY_FIELD = (
    "base_url",
    "region",
    "deployment",
    "api_version",
    "project",
    "location",
)
# Each of these becomes part of a host name or path.
_SHAPES = {
    "region": r"[a-z]{2}(-[a-z]+)+-[0-9]+",
    "location": r"[a-z]+(-[a-z]+[0-9]*)*",
    "project": r"[a-z0-9][a-z0-9.:-]*",
    "deployment": r"[A-Za-z0-9_-][A-Za-z0-9._-]*",
}


class CoreV2EmbeddingConfig(BaseModel):
    """Embedding configuration for core.v2 — 1:1 parity with v1's model."""

    model_config = ConfigDict(hide_input_in_errors=True)

    provider: Literal[
        "local",
        "openai",
        "ollama",
        "cohere",
        "voyage",
        "gemini",
        "azure",
        "mistral",
        "bedrock",
    ] = Field(
        default="local",
        description=(
            "local runs on this machine; the others send text to "
            "their service (openai: any OpenAI-compatible endpoint)"
        ),
    )
    model_name: str = Field(
        default=DEFAULT_LOCAL_MODEL,
        description="Embedding model name, as the provider knows it",
    )
    base_url: Optional[str] = Field(
        default=None,
        description=(
            "Endpoint for openai, ollama, cohere or azure; unset means the "
            "provider's default"
        ),
    )
    region: Optional[str] = Field(default=None, description="AWS region for bedrock")
    deployment: Optional[str] = Field(default=None, description="Azure deployment")
    api_version: Optional[str] = Field(default=None, description="Azure API version")
    project: Optional[str] = Field(
        default=None, description="Google Cloud project: gemini through Vertex AI"
    )
    location: Optional[str] = Field(
        default=None, description="Vertex AI location, such as us-central1"
    )
    batch_size: int = Field(
        default=32, ge=1, description="Batch size for embedding generation"
    )

    _secrets = model_validator(mode="before")(_no_secrets)
    _url = field_validator("base_url")(_clean_url)

    @field_validator(*_SHAPES)
    @classmethod
    def _shape(cls, value: Optional[str], info: ValidationInfo) -> Optional[str]:
        if value is not None and not re.fullmatch(_SHAPES[str(info.field_name)], value):
            raise ValueError(f"not a valid {info.field_name}")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "CoreV2EmbeddingConfig":
        fields = _PROVIDER_FIELDS.get(self.provider, ())
        taken = {name.rstrip("!") for name in fields}
        for name in _EVERY_FIELD:
            if getattr(self, name) and name not in taken:
                raise _inconsistent(f"provider {self.provider} takes no {name}")
        for name in fields:
            if name.endswith("!") and not getattr(self, name[:-1]):
                raise _inconsistent(f"provider {self.provider} needs {name[:-1]}")
        if bool(self.project) != bool(self.location):
            raise _inconsistent("set project and location together")
        if (
            self.provider not in LOCAL_PROVIDERS
            and self.model_name == DEFAULT_LOCAL_MODEL
        ):
            raise _inconsistent(f"set model_name for provider {self.provider}")
        return self


class CoreV2StorageConfig(BaseModel):
    """``[core.v2.storage]``: the vector store of NEW collections."""

    model_config = ConfigDict(hide_input_in_errors=True)

    vector_store: Literal["simple", "qdrant", "pgvector", "milvus", "weaviate"] = Field(
        default="simple",
        description="simple (local files), qdrant, pgvector, milvus or weaviate",
    )
    url: Optional[str] = Field(
        default=None,
        description=(
            "Server of the store; unset qdrant and milvus run inside the collection"
        ),
    )

    _secrets = model_validator(mode="before")(_no_secrets)
    _url = field_validator("url")(_clean_url)

    @model_validator(mode="after")
    def _consistent(self) -> "CoreV2StorageConfig":
        if self.vector_store == "simple" and self.url:
            raise _inconsistent("url needs a vector_store other than simple")
        if self.vector_store in ("pgvector", "weaviate") and not self.url:
            raise _inconsistent(f"{self.vector_store} needs a url")
        if self.url and self.vector_store in ("milvus", "weaviate"):
            parts = urlsplit(self.url)
            if parts.scheme not in ("http", "https"):
                raise _inconsistent(f"{self.vector_store} needs an http(s) url")
            if parts.path and self.vector_store == "weaviate":
                raise _inconsistent(f"{self.vector_store} takes a url without a path")
        return self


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
    evidence_mode: EvidenceMode = Field(
        default="lead", description="Attach targeted supporting passages when requested"
    )
    max_response_bytes: int | None = Field(
        default=None, ge=1, description="Maximum compact UTF-8 bytes in the search body"
    )
    prerank: bool = Field(
        default=False,
        description="Promote exact scoped paths, tracker keys and definitions",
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
    "CoreV2StorageConfig",
]
