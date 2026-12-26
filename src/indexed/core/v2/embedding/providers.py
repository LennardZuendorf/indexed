"""Opt-in embedding providers. A new provider is one entry in ``_BUILDERS``.

Each uses a LlamaIndex integration from an optional extra, imported on use.
Every endpoint and key is passed explicitly: the SDKs would otherwise read
their own variables, which can redirect a request or add a credential.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Callable, Generator

from loguru import logger

from indexed.core.errors import BackendError
from indexed.core.v2 import egress

if TYPE_CHECKING:
    from llama_index.core.base.embeddings.base import BaseEmbedding

    from indexed.core.v2.config_models import CoreV2EmbeddingConfig


def _isolate(client: Any) -> Any:
    """Drop what the openai SDK read from the environment into its headers."""
    client.organization = client.project = client.admin_api_key = None
    client._custom_headers = {}
    return client


def _key(config: "CoreV2EmbeddingConfig", url: str, variable: str) -> str:
    """The key for ``url``; a custom endpoint may need none."""
    key = egress.embedding_api_key(url, config.provider)
    if key is None and config.base_url is None:
        raise BackendError(f"Set {variable} in the environment or ~/.indexed/.env.")
    return key or "none"


def _openai(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    from llama_index.embeddings.openai_like import OpenAILikeEmbedding

    url = egress.endpoint(config)
    assert url is not None
    key = egress.embedding_api_key(url)
    if key is None and url == egress.OPENAI_URL:
        raise BackendError("Set OPENAI_API_KEY in the environment or ~/.indexed/.env.")
    egress.announce(url, "document and query text")
    # key and api_base are always explicit: the integration would otherwise
    # read OPENAI_* variables and could send that key to another server.
    embedding_class = OpenAILikeEmbedding
    if url != egress.OPENAI_URL:
        # The openai SDK adds OPENAI_ORG_ID, OPENAI_PROJECT_ID and
        # OPENAI_CUSTOM_HEADERS (which can replace the key) to any endpoint.
        class _CustomEndpoint(OpenAILikeEmbedding):
            def _get_client(self) -> Any:
                return _isolate(super()._get_client())

            def _get_aclient(self) -> Any:
                return _isolate(super()._get_aclient())

        embedding_class = _CustomEndpoint
    # Newlines become spaces in the OpenAI-based classes; left as upstream does it.
    return embedding_class(
        model_name=config.model_name,
        api_base=url,
        api_key=key or "none",
        embed_batch_size=config.batch_size,
        max_retries=3,
    )


def _ollama(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    from llama_index.embeddings.ollama import OllamaEmbedding

    url = egress.endpoint(config)
    assert url is not None
    egress.announce(url, "document and query text")
    model = OllamaEmbedding(
        model_name=config.model_name,
        base_url=url,
        embed_batch_size=config.batch_size,
    )
    key = egress.embedding_api_key(url, "ollama")
    # The ollama client adds OLLAMA_API_KEY to any host.
    for client in (model._client, model._async_client):
        headers = client._client.headers
        headers.pop("authorization", None)
        if key:
            headers["authorization"] = f"Bearer {key}"
    return model


def _cohere(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    from llama_index.embeddings.cohere import CohereEmbedding

    url = egress.endpoint(config)
    assert url is not None
    key = _key(config, url, "COHERE_API_KEY")
    egress.announce(url, "document and query text")
    return CohereEmbedding(
        model_name=config.model_name,
        api_key=key,
        base_url=url,
        # The API takes at most 96 texts a request.
        embed_batch_size=min(config.batch_size, 96),
        max_retries=3,
    )


def _voyage(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    import voyageai
    from llama_index.embeddings.voyageai import VoyageEmbedding

    url = egress.endpoint(config)
    assert url is not None
    key = _key(config, url, "VOYAGE_API_KEY")
    egress.announce(url, "document and query text")
    model = VoyageEmbedding(
        model_name=config.model_name,
        voyage_api_key=key,
        embed_batch_size=config.batch_size,
        truncation=True,
    )
    # The integration takes no URL; pin the one that was checked.
    model._client = voyageai.Client(api_key=key, base_url=url, max_retries=3)
    model._aclient = voyageai.AsyncClient(api_key=key, base_url=url, max_retries=3)
    return model


_environ_lock = threading.Lock()


@contextmanager
def _without(*names: str) -> Generator[None, None, None]:
    """Hide variables from an SDK while it builds its client."""
    with _environ_lock:
        hidden = {n: os.environ.pop(n) for n in names if n in os.environ}
        try:
            yield
        finally:
            os.environ.update(hidden)


def _gemini(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    from google.genai.types import HttpOptions
    from llama_index.embeddings.google_genai import GoogleGenAIEmbedding

    url = egress.endpoint(config)
    assert url is not None
    options: dict[str, Any] = {}
    if config.project and config.location:
        import google.auth

        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        options["vertexai_config"] = {
            "project": config.project,
            "location": config.location,
            "credentials": credentials,
        }
        host = egress.vertex_host(config.location)
    else:
        options["api_key"] = _key(config, url, "GEMINI_API_KEY")
        host = url
    egress.announce(url, "document and query text")
    # Set at all, even to "false", these make the integration drop the API key.
    with _without("GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE"):
        return GoogleGenAIEmbedding(
            model_name=config.model_name,
            # Pinned: GOOGLE_GEMINI_BASE_URL and GOOGLE_VERTEX_BASE_URL redirect.
            http_options=HttpOptions(base_url=f"{host}/"),
            embed_batch_size=min(config.batch_size, 100),
            **options,
        )


def _azure(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    from llama_index.embeddings.azure_openai import AzureOpenAIEmbedding

    url = egress.endpoint(config)
    assert url is not None and config.base_url is not None
    key = egress.embedding_api_key(config.base_url, "azure")
    if key is None:
        raise BackendError(
            "Set AZURE_OPENAI_API_KEY (sent to Azure hosts) or "
            "INDEXED_EMBEDDING_API_KEY (any other host)."
        )
    egress.announce(url, "document and query text")

    class _Isolated(AzureOpenAIEmbedding):
        def _get_client(self) -> Any:
            return _isolate(super()._get_client())

        def _get_aclient(self) -> Any:
            return _isolate(super()._get_aclient())

    return _Isolated(
        model_name=config.model_name,
        azure_endpoint=config.base_url,
        azure_deployment=config.deployment,
        api_version=config.api_version or "",
        api_key=key,
        use_azure_ad=False,
        embed_batch_size=config.batch_size,
        max_retries=3,
    )


def _mistral(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    from llama_index.embeddings.mistralai import MistralAIEmbedding
    from mistralai.client import Mistral

    url = egress.endpoint(config)
    assert url is not None
    key = _key(config, url, "MISTRAL_API_KEY")
    egress.announce(url, "document and query text")
    model = MistralAIEmbedding(
        model_name=config.model_name,
        api_key=key,
        embed_batch_size=config.batch_size,
    )
    model._client = Mistral(api_key=key, server_url=url)
    return model


def _bedrock(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    import boto3
    from botocore.config import Config
    from llama_index.embeddings.bedrock import BedrockEmbedding

    url = egress.endpoint(config)
    assert url is not None
    # boto3's standard chain: AWS_* variables, ~/.aws, then the machine's role.
    session = boto3.session.Session()
    if (
        not os.environ.get("AWS_BEARER_TOKEN_BEDROCK")
        and session.get_credentials() is None
    ):
        raise BackendError(
            "No AWS credentials found. Set AWS_PROFILE or the AWS_* key "
            "variables, or configure ~/.aws."
        )
    if "cohere." in config.model_name:
        logger.warning(
            "Cohere models on Bedrock embed only the first 2048 characters of "
            "each text."
        )
    egress.announce(url, "document and query text")
    # An explicit endpoint_url wins over AWS_ENDPOINT_URL*.
    client = session.client(
        "bedrock-runtime",
        region_name=config.region,
        endpoint_url=url,
        config=Config(retries={"max_attempts": 3, "mode": "standard"}),
    )
    return BedrockEmbedding(
        model_name=config.model_name,
        region_name=config.region,
        client=client,
        embed_batch_size=min(config.batch_size, 96),
    )


_BUILDERS: dict[str, Callable[["CoreV2EmbeddingConfig"], "BaseEmbedding"]] = {
    "openai": _openai,
    "ollama": _ollama,
    "cohere": _cohere,
    "voyage": _voyage,
    "gemini": _gemini,
    "azure": _azure,
    "mistral": _mistral,
    "bedrock": _bedrock,
}


def build_remote(config: "CoreV2EmbeddingConfig") -> "BaseEmbedding":
    try:
        return _BUILDERS[config.provider](config)
    except ImportError as exc:
        raise BackendError(
            f"Provider '{config.provider}' needs an extra: install "
            f"indexed-sh[{config.provider}]."
        ) from exc
