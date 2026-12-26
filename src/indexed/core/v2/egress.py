"""What may leave this machine: opt-in checks, keys and the visible notice.

A collection records its provider and store. A remote one is used only while the
user's own config names the same one, so copying a collection, changing config or
cloning a repository never silently sends content somewhere else.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Optional, TypeVar
from urllib.parse import urlsplit

from loguru import logger
from pydantic import BaseModel, ValidationError

from indexed.config.path_utils import get_by_path
from indexed.config.trust import LOCAL_PROVIDERS, destination
from indexed.core.errors import BackendError
from indexed.core.v2.config_models import CoreV2EmbeddingConfig, CoreV2StorageConfig

if TYPE_CHECKING:
    from indexed.core.v2.manifest import V2EmbeddingInfo

OPENAI_URL = "https://api.openai.com/v1"
OLLAMA_URL = "http://localhost:11434"
COHERE_URL = "https://api.cohere.com"
VOYAGE_URL = "https://api.voyageai.com/v1"
#: Where voyage sends a MongoDB Atlas key (``al-``).
VOYAGE_ATLAS_URL = "https://ai.mongodb.com/v1"
GEMINI_URL = "https://generativelanguage.googleapis.com"
MISTRAL_URL = "https://api.mistral.ai"

_DEFAULTS = {
    "openai": OPENAI_URL,
    "ollama": OLLAMA_URL,
    "cohere": COHERE_URL,
    "gemini": GEMINI_URL,
    "mistral": MISTRAL_URL,
}
#: Each provider's own key variables and the hosts those keys were issued for.
_NATIVE_KEYS = {
    "openai": (("OPENAI_API_KEY",), (OPENAI_URL,)),
    "cohere": (("COHERE_API_KEY", "CO_API_KEY"), (COHERE_URL,)),
    "voyage": (("VOYAGE_API_KEY",), (VOYAGE_URL, VOYAGE_ATLAS_URL)),
    "gemini": (("GOOGLE_API_KEY", "GEMINI_API_KEY"), (GEMINI_URL,)),
    "mistral": (("MISTRAL_API_KEY",), (MISTRAL_URL,)),
}
_AZURE_HOSTS = (
    ".openai.azure.com",
    ".cognitiveservices.azure.com",
    ".services.ai.azure.com",
    ".openai.azure.us",
    ".openai.azure.cn",
)

_announced: set[tuple[str, str]] = set()


def vertex_host(location: str) -> str:
    if location == "global":
        return "https://aiplatform.googleapis.com"
    if location in ("us", "eu"):
        return f"https://aiplatform.{location}.rep.googleapis.com"
    return f"https://{location}-aiplatform.googleapis.com"


def endpoint(config: "CoreV2EmbeddingConfig") -> Optional[str]:
    """Where a provider sends text; ``None`` for a local one."""
    provider = config.provider
    if provider in LOCAL_PROVIDERS:
        return None
    if provider == "bedrock":
        region = config.region or ""
        suffix = ".cn" if region.startswith("cn-") else ""
        return f"https://bedrock-runtime.{region}.amazonaws.com{suffix}"
    if provider == "azure":
        return f"{config.base_url}/openai/deployments/{config.deployment}"
    if provider == "gemini" and config.project and config.location:
        return (
            f"{vertex_host(config.location)}/v1beta1/projects/{config.project}"
            f"/locations/{config.location}"
        )
    if provider == "voyage":
        # voyage has no URL setting: the key's prefix picks the host.
        key = os.environ.get("INDEXED_EMBEDDING_API_KEY") or os.environ.get(
            "VOYAGE_API_KEY", ""
        )
        return VOYAGE_ATLAS_URL if key.startswith("al-") else VOYAGE_URL
    return config.base_url or _DEFAULTS[provider]


def announce(url: str, what: str) -> None:
    """Warn once per process when ``what`` goes to a host other than this one."""
    host = urlsplit(url).hostname or url
    if host in {"localhost", "::1"} or host.startswith("127."):
        return
    if (host, what) not in _announced:
        _announced.add((host, what))
        logger.warning(f"Sending {what} to {host}. It leaves this machine.")


def embedding_api_key(url: str, provider: str = "openai") -> Optional[str]:
    """A provider's own key variable is only ever sent to that provider."""
    key = os.environ.get("INDEXED_EMBEDDING_API_KEY")
    if key:
        return key
    if provider == "azure":
        parts = urlsplit(url)
        host = parts.hostname or ""
        own = parts.scheme == "https" and host.endswith(_AZURE_HOSTS)
        names: tuple[str, ...] = ("AZURE_OPENAI_API_KEY",)
    else:
        names, urls = _NATIVE_KEYS.get(provider, ((), ()))
        own = url in urls
    if not own:
        return None
    return next((os.environ[n] for n in names if os.environ.get(n)), None)


Model = TypeVar("Model", bound=BaseModel)


def _trusted(section: str, model: type[Model], **overrides: Any) -> Model:
    """``section`` as the user's own config and environment have it."""
    from indexed.config import get_config

    raw = get_by_path(get_config().store.read_trusted(), section, default={})
    try:
        return model.model_validate({**(raw or {}), **overrides})
    except (ValidationError, TypeError) as exc:
        raise BackendError(
            f"{section} in ~/.indexed/config.toml or the environment is invalid. "
            "Check it with `indexed config validate`."
        ) from exc


def authorize_new(
    embedding: CoreV2EmbeddingConfig, storage: CoreV2StorageConfig
) -> None:
    """A new collection goes remote only where the user's own config says."""
    checks = (
        ("core.v2.embedding", embedding, {"model_name": embedding.model_name}),
        ("core.v2.storage", storage, {}),
    )
    for section, wanted, overrides in checks:
        target = destination(section, wanted.model_dump())
        if target is None:
            continue
        allowed = _trusted(section, type(wanted), **overrides)
        if target != destination(section, allowed.model_dump()):
            raise BackendError(
                f"{section} names a remote destination that only the workspace "
                ".indexed/config.toml asks for. A repository cannot opt in: set "
                "it in ~/.indexed/config.toml or in INDEXED__* variables."
            )


def authorize_embedding(info: "V2EmbeddingInfo") -> CoreV2EmbeddingConfig:
    """The config that rebuilds a collection's embedder, if it may run."""
    if info.provider in LOCAL_PROVIDERS:
        return CoreV2EmbeddingConfig.model_validate(
            {"provider": info.provider, "model_name": info.model}
        )
    current = _trusted(
        "core.v2.embedding", CoreV2EmbeddingConfig, model_name=info.model
    )
    if current.provider != info.provider or endpoint(current) != info.base_url:
        raise BackendError(
            f"This collection was built with provider {info.provider!r} "
            f"(model {info.model!r}, {info.base_url}). Using it sends text there. "
            "To allow that, set core.v2.embedding provider and its endpoint "
            "settings to match in ~/.indexed/config.toml, or rebuild the "
            "collection."
        )
    return current


def authorize_store(kind: str, url: Optional[str]) -> None:
    """A store on a server is used only while config names that same server."""
    if url is None:
        return
    current = _trusted("core.v2.storage", CoreV2StorageConfig)
    if current.vector_store != kind or current.url != url:
        raise BackendError(
            f"This collection's vectors are in {kind} at {url}. To allow "
            "connecting, set core.v2.storage vector_store and url to match in "
            "~/.indexed/config.toml, or rebuild the collection."
        )


def check_dimension(found: int, info: "V2EmbeddingInfo") -> None:
    if found != info.dimension:
        raise BackendError(
            f"Model {info.model!r} returned dimension {found}, but the collection "
            f"was built with dimension {info.dimension}. Rebuild the collection."
        )
