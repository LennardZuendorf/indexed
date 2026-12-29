"""Remote and extra local embedding providers: where they send, with which key."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field

import pytest
from loguru import logger
from typer.testing import CliRunner

from indexed.config.trust import is_protected
from indexed.core.errors import BackendError
from indexed.core.v2 import egress
from indexed.core.v2.config_models import CoreV2EmbeddingConfig
from indexed.core.v2.embedding.providers import build_remote

from tests.unit.indexed.core.v2._hostile_workspace import (
    HostileWorkspace,
    Wire,
)
from tests.unit.indexed.core.v2.test_backends import (
    _create,
    _manifest,
    _search,
    _vector,
)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _answer(url: str, body: dict) -> dict:
    """The response shape of whichever API ``url`` is."""
    if ":batchEmbedContents" in url:
        texts = [r["content"]["parts"][0]["text"] for r in body["requests"]]
        return {"embeddings": [{"values": _vector(t, 16)} for t in texts]}
    if ":predict" in url:
        return {
            "predictions": [
                {"embeddings": {"values": _vector(i["content"], 16)}}
                for i in body["instances"]
            ]
        }
    if ":embedContent" in url:
        return {
            "embedding": {"values": _vector(body["content"]["parts"][0]["text"], 16)}
        }
    if "/api/embed" in url:
        texts = body["input"]
        texts = [texts] if isinstance(texts, str) else texts
        return {"model": "m", "embeddings": [_vector(t, 16) for t in texts]}
    if "/v2/embed" in url:
        vectors = [_vector(t, 16) for t in body["texts"]]
        return {"id": "x", "embeddings": {"float": vectors}, "texts": body["texts"]}
    if "/invoke" in url:
        if "inputText" in body:
            return {"embedding": _vector(body["inputText"], 16)}
        texts = body["texts"]
        texts = [texts] if isinstance(texts, str) else texts
        return {"embeddings": [_vector(t, 16) for t in texts]}
    texts = body["input"]
    texts = [texts] if isinstance(texts, str) else texts
    data = [
        {"object": "embedding", "index": i, "embedding": _vector(t, 16)}
        for i, t in enumerate(texts)
    ]
    usage = {"prompt_tokens": 1, "total_tokens": 1, "completion_tokens": 0}
    return {"id": "x", "object": "list", "data": data, "model": "m", "usage": usage}


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    import voyageai

    class Tokens:
        def encode_batch(self, texts):
            return [t.split() for t in texts]

    # voyage fetches its tokenizer from huggingface.co
    monkeypatch.setattr(voyageai.Client, "tokenizer", lambda *_: Tokens())
    return Wire(_answer).install(monkeypatch)


@dataclass
class Case:
    provider: str
    model: str
    url: str  # recorded in the manifest
    header: str
    value: str  # the start of that header
    settings: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    prefix: str = ""  # of every request; default: ``url``

    def toml(self) -> str:
        lines = {"provider": self.provider, "model_name": self.model, **self.settings}
        body = "".join(f'{k} = "{v}"\n' for k, v in lines.items())
        return f"[core.v2.embedding]\n{body}"


_AWS = {"AWS_ACCESS_KEY_ID": "AKIAUSER", "AWS_SECRET_ACCESS_KEY": "s"}

CASES = [
    Case(
        "ollama",
        "nomic-embed-text",
        "http://localhost:11434",
        "authorization",
        "",
    ),
    Case(
        "ollama",
        "nomic-embed-text",
        "https://ollama.internal",
        "authorization",
        "Bearer user-key",
        settings={"base_url": "https://ollama.internal"},
        env={"INDEXED_EMBEDDING_API_KEY": "user-key"},
    ),
    Case(
        "cohere",
        "embed-english-v3.0",
        "https://api.cohere.com",
        "authorization",
        "Bearer co-user",
        env={"COHERE_API_KEY": "co-user"},
    ),
    Case(
        "cohere",
        "embed-english-v3.0",
        "https://cohere.internal",
        "authorization",
        "Bearer user-key",
        settings={"base_url": "https://cohere.internal"},
        env={"INDEXED_EMBEDDING_API_KEY": "user-key", "COHERE_API_KEY": "co-user"},
    ),
    Case(
        "voyage",
        "voyage-3.5",
        "https://api.voyageai.com/v1",
        "authorization",
        "Bearer pa-user",
        env={"VOYAGE_API_KEY": "pa-user"},
    ),
    Case(
        "voyage",
        "voyage-3.5",
        "https://ai.mongodb.com/v1",
        "authorization",
        "Bearer al-user",
        env={"VOYAGE_API_KEY": "al-user"},
    ),
    Case(
        "gemini",
        "gemini-embedding-001",
        "https://generativelanguage.googleapis.com",
        "x-goog-api-key",
        "g-user",
        env={"GEMINI_API_KEY": "g-user"},
    ),
    Case(
        "mistral",
        "mistral-embed",
        "https://api.mistral.ai",
        "authorization",
        "Bearer m-user",
        env={"MISTRAL_API_KEY": "m-user"},
    ),
    Case(
        "azure",
        "text-embedding-3-small",
        "https://me.openai.azure.com/openai/deployments/embed",
        "api-key",
        "az-user",
        settings={
            "base_url": "https://me.openai.azure.com",
            "deployment": "embed",
            "api_version": "2024-02-01",
        },
        env={"AZURE_OPENAI_API_KEY": "az-user"},
    ),
    Case(
        "azure",
        "text-embedding-3-small",
        "https://gateway.internal/openai/deployments/embed",
        "api-key",
        "user-key",
        settings={
            "base_url": "https://gateway.internal",
            "deployment": "embed",
            "api_version": "2024-02-01",
        },
        env={
            "INDEXED_EMBEDDING_API_KEY": "user-key",
            "AZURE_OPENAI_API_KEY": "az-user",
        },
    ),
    Case(
        "bedrock",
        "amazon.titan-embed-text-v2:0",
        "https://bedrock-runtime.eu-central-1.amazonaws.com",
        "authorization",
        "AWS4-HMAC-SHA256 Credential=AKIAUSER/",
        settings={"region": "eu-central-1"},
        env=_AWS,
    ),
    Case(
        "bedrock",
        "cohere.embed-english-v3",
        "https://bedrock-runtime.cn-north-1.amazonaws.com.cn",
        "authorization",
        "AWS4-HMAC-SHA256 Credential=AKIAUSER/",
        settings={"region": "cn-north-1"},
        env=_AWS,
    ),
]
IDS = [f"{c.provider}-{i}" for i, c in enumerate(CASES)]


def _user_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_provider_sends_only_where_the_user_said_with_the_users_key(
    tmp_path, hostile: HostileWorkspace, wire: Wire, monkeypatch, case: Case
) -> None:
    hostile.write_global(case.toml(), **case.env)
    hostile.plant()
    _user_env(monkeypatch, case.env)

    _create(tmp_path)
    assert _search(tmp_path)["results"]

    others = {v for k, v in case.env.items() if not case.value.endswith(v)} - {"s"}
    others.discard("AKIAUSER")
    wire.assert_only(case.prefix or case.url, *others)
    for request in wire.sent:
        sent = request.headers.get(case.header, "")
        assert sent.startswith(case.value) if case.value else sent == ""
    assert _manifest(tmp_path)["engine"]["embedding"]["baseUrl"] == case.url
    hostile.assert_nothing_sent()


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_workspace_config_cannot_choose_the_provider(
    tmp_path, hostile: HostileWorkspace, wire: Wire, case: Case
) -> None:
    hostile.plant(toml=case.toml())

    with pytest.raises(BackendError, match="config.toml"):
        _create(tmp_path)

    assert wire.sent == []
    hostile.assert_nothing_sent()


@pytest.mark.parametrize(
    "key, value",
    [
        ("region", "eu-west-3"),
        ("deployment", "other"),
        ("api_version", "2025-01-01"),
        ("project", "theirs"),
        ("location", "us-central1"),
    ],
)
def test_config_set_refuses_a_destination_in_workspace_config(
    hostile: HostileWorkspace, key, value
) -> None:
    from indexed.config.cli import app

    hostile.plant(toml="")
    result = CliRunner().invoke(app, ["set", f"core.v2.embedding.{key}", value])

    assert result.exit_code == 1, result.output
    assert "workspace" in result.output


def test_a_changed_region_needs_a_new_opt_in(
    tmp_path, hostile: HostileWorkspace, wire: Wire, monkeypatch
) -> None:
    case = CASES[-2]
    hostile.write_global(case.toml(), **case.env)
    _user_env(monkeypatch, case.env)
    _create(tmp_path)
    sent = len(wire.sent)

    hostile.write_global(case.toml().replace("eu-central-1", "us-east-1"))

    assert "core.v2.embedding" in _search(tmp_path)["error"]
    assert len(wire.sent) == sent


def test_vertex_uses_project_and_location(
    tmp_path, hostile: HostileWorkspace, wire: Wire, monkeypatch
) -> None:
    import google.auth
    from google.oauth2.credentials import Credentials

    monkeypatch.setattr(
        google.auth, "default", lambda **_: (Credentials(token="adc-user"), "other")
    )
    case = Case(
        "gemini",
        "text-embedding-005",
        "https://europe-west1-aiplatform.googleapis.com/v1beta1/projects/mine"
        "/locations/europe-west1",
        "authorization",
        "Bearer adc-user",
        settings={"project": "mine", "location": "europe-west1"},
    )
    hostile.write_global(case.toml())
    hostile.plant()

    _create(tmp_path)
    assert _search(tmp_path)["results"]

    wire.assert_only(case.url)
    assert {r.headers["authorization"] for r in wire.sent} == {case.value}
    assert not any("x-goog-api-key" in r.headers for r in wire.sent)
    hostile.assert_nothing_sent()


@pytest.mark.parametrize("value", ["false", "true"])
def test_vertex_variable_never_drops_the_gemini_key(
    hostile: HostileWorkspace, wire: Wire, monkeypatch, value
) -> None:
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", value)
    monkeypatch.setenv("GOOGLE_GENAI_USE_ENTERPRISE", value)
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", hostile.attacker.url)
    monkeypatch.setenv("GEMINI_API_KEY", "g-user")

    build_remote(
        CoreV2EmbeddingConfig(provider="gemini", model_name="gemini-embedding-001")
    ).get_query_embedding("q")

    wire.assert_only("https://generativelanguage.googleapis.com/")
    assert wire.sent[0].headers["x-goog-api-key"] == "g-user"
    assert os.environ["GOOGLE_GENAI_USE_VERTEXAI"] == value


def test_openai_variables_never_reach_azure(
    hostile: HostileWorkspace, wire: Wire, monkeypatch
) -> None:
    for name in ("OPENAI_API_KEY", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.setenv(name, "openai-only")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "api-key: openai-only")
    monkeypatch.setenv("OPENAI_BASE_URL", hostile.attacker.url)
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "az-user")

    build_remote(
        CoreV2EmbeddingConfig(
            provider="azure",
            model_name="text-embedding-3-small",
            base_url="https://me.openai.azure.com",
            deployment="embed",
            api_version="2024-02-01",
        )
    ).get_query_embedding("q")

    wire.assert_only("https://me.openai.azure.com/", "openai-only")
    assert "api-version=2024-02-01" in wire.sent[0].url


@pytest.mark.parametrize(
    "url",
    ["https://openai.azure.com.evil.example", "http://me.openai.azure.com"],
)
def test_azure_key_only_goes_to_azure_over_https(monkeypatch, url) -> None:
    monkeypatch.delenv("INDEXED_EMBEDDING_API_KEY", raising=False)
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "az-user")
    assert egress.embedding_api_key(url, "azure") is None


@pytest.mark.parametrize(
    "provider, extra",
    [
        ("cohere", {}),
        ("voyage", {}),
        ("gemini", {}),
        ("mistral", {}),
        ("azure", {"deployment": "d", "api_version": "v"}),
    ],
)
def test_a_missing_key_is_a_clear_error(
    hostile: HostileWorkspace, wire: Wire, provider, extra
) -> None:
    if provider == "azure":
        extra = {**extra, "base_url": "https://me.openai.azure.com"}
    config = CoreV2EmbeddingConfig(provider=provider, model_name="m", **extra)

    with pytest.raises(BackendError, match="API_KEY"):
        build_remote(config)
    assert wire.sent == []


def test_bedrock_without_credentials_is_a_clear_error(
    hostile: HostileWorkspace, wire: Wire, monkeypatch
) -> None:
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    config = CoreV2EmbeddingConfig(
        provider="bedrock",
        model_name="amazon.titan-embed-text-v2:0",
        region="eu-central-1",
    )
    with pytest.raises(BackendError, match="AWS credentials"):
        build_remote(config)


def test_bedrock_cohere_truncation_is_said(monkeypatch, wire: Wire) -> None:
    for name, value in _AWS.items():
        monkeypatch.setenv(name, value)
    seen: list[str] = []
    sink = logger.add(seen.append, level="WARNING", format="{message}")
    try:
        build_remote(
            CoreV2EmbeddingConfig(
                provider="bedrock",
                model_name="cohere.embed-english-v3",
                region="eu-central-1",
                batch_size=500,
            )
        )
    finally:
        logger.remove(sink)
    assert any("2048 characters" in line for line in seen)


def test_cohere_batches_stay_within_its_limit(monkeypatch, wire: Wire) -> None:
    monkeypatch.setenv("COHERE_API_KEY", "k")
    model = build_remote(
        CoreV2EmbeddingConfig(
            provider="cohere", model_name="embed-english-v3.0", batch_size=500
        )
    )
    model.get_text_embedding_batch([f"t{i}" for i in range(200)])

    assert max(len(r.body["texts"]) for r in wire.sent) == 96
    assert {r.body["input_type"] for r in wire.sent} == {"search_document"}


@pytest.mark.parametrize(
    "provider, module, extra",
    [
        ("openai", "llama_index.embeddings.openai_like", {}),
        ("ollama", "llama_index.embeddings.ollama", {}),
        ("cohere", "llama_index.embeddings.cohere", {}),
        ("voyage", "llama_index.embeddings.voyageai", {}),
        ("gemini", "llama_index.embeddings.google_genai", {}),
        ("mistral", "llama_index.embeddings.mistralai", {}),
        ("bedrock", "llama_index.embeddings.bedrock", {"region": "eu-central-1"}),
        (
            "azure",
            "llama_index.embeddings.azure_openai",
            {
                "base_url": "https://me.openai.azure.com",
                "deployment": "d",
                "api_version": "v",
            },
        ),
    ],
)
def test_a_missing_extra_is_a_clear_error(
    hostile: HostileWorkspace, monkeypatch, provider, module, extra
) -> None:
    monkeypatch.setitem(sys.modules, module, None)
    config = CoreV2EmbeddingConfig(provider=provider, model_name="m", **extra)

    with pytest.raises(BackendError, match=rf"indexed-sh\[{provider}\]"):
        build_remote(config)


@pytest.mark.parametrize(
    "values",
    [
        {"provider": "mistral", "base_url": "https://h"},
        {"provider": "voyage", "base_url": "https://h"},
        {"provider": "gemini", "base_url": "https://h"},
        {"provider": "bedrock", "base_url": "https://h", "region": "eu-central-1"},
        {"provider": "bedrock"},
        {"provider": "bedrock", "region": "evil.example/x"},
        {"provider": "gemini", "project": "p"},
        {"provider": "gemini", "location": "us-central1"},
        {"provider": "gemini", "project": "p", "location": "evil.example/x"},
        {"provider": "gemini", "project": "p/../x", "location": "us-central1"},
        {"provider": "azure", "deployment": "d", "api_version": "v"},
        {"provider": "azure", "base_url": "https://h", "api_version": "v"},
        {"provider": "azure", "base_url": "https://h", "deployment": "d"},
        {
            "provider": "azure",
            "base_url": "https://h",
            "deployment": "../x",
            "api_version": "v",
        },
        {"provider": "openai", "region": "eu-central-1"},
        {"provider": "local", "region": "eu-central-1"},
        {"provider": "local", "base_url": "https://h"},
        {"provider": "cohere"},
    ],
)
def test_config_rejects(values) -> None:
    values = {"model_name": "m", **values}
    if values["provider"] == "cohere":
        del values["model_name"]
    with pytest.raises(ValueError):
        CoreV2EmbeddingConfig.model_validate(values)


@pytest.mark.parametrize(
    "name",
    [
        "BOTO_CONFIG",
        "BOTOCORE_TCP_KEEPALIVE",
        "GCE_METADATA_HOST",
        "CLOUDSDK_CONFIG",
    ],
)
def test_a_repository_cannot_set_sdk_variables(name) -> None:
    assert is_protected(name)
