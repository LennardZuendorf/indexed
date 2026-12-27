"""Opt-in remote embedding providers and vector stores (#66, #7).

The provider is a local fake of the OpenAI embeddings endpoint and Qdrant runs
embedded, so both paths go through their real LlamaIndex integrations. Live
Qdrant-server and pgvector checks run only when their URL is set.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Iterator

import pytest
from loguru import logger
from pytest_httpserver import HTTPServer
from qdrant_client import QdrantClient
from werkzeug import Request, Response

from indexed.config import reload
from indexed.core.errors import BackendError
from indexed.core.v2 import backends, egress, ingestion, retrieval, services
from indexed.core.v2.config_models import (
    CoreV2EmbeddingConfig,
    CoreV2StorageConfig,
)
from indexed.protocols import SourceConfig

from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    make_update_manifest_factory,
    mock_embedding,
)

DOCS = [
    make_doc("docs/alpha.md", ["penguins migrate south"]),
    make_doc("docs/beta.md", ["walruses nap on ice"]),
]


def _vector(text: str, width: int) -> list[float]:
    """A bag-of-words vector: shared words mean a higher cosine."""
    vector = [0.001] * width
    for word in text.lower().split():
        vector[hashlib.sha256(word.encode()).digest()[0] % width] += 1.0
    return vector


class FakeProvider:
    def __init__(self, server: HTTPServer) -> None:
        self.width = 16
        self.inputs: list[str] = []
        self.auth: list[str] = []
        self.url = server.url_for("/v1")
        server.expect_request("/v1/embeddings").respond_with_handler(self._handle)

    def _handle(self, request: Request) -> Response:
        texts = request.get_json()["input"]
        texts = [texts] if isinstance(texts, str) else texts
        self.inputs.extend(texts)
        self.auth.append(request.headers.get("Authorization", ""))
        data = [
            {"object": "embedding", "index": i, "embedding": _vector(t, self.width)}
            for i, t in enumerate(texts)
        ]
        body = {"object": "list", "data": data, "model": "fake", "usage": {}}
        return Response(json.dumps(body), content_type="application/json")


@pytest.fixture
def provider(httpserver: HTTPServer) -> FakeProvider:
    return FakeProvider(httpserver)


@pytest.fixture
def configure(monkeypatch: pytest.MonkeyPatch) -> Iterator:
    """Set ``core.v2.*`` through the real ``INDEXED__`` env layer."""
    from indexed.cli.composition import register_app_config

    for name in list(os.environ):
        if name.startswith(("INDEXED__", "OPENAI_", "INDEXED_EMBEDDING")):
            monkeypatch.delenv(name)

    def apply(**values: str | None) -> None:
        for key, value in values.items():
            env = "INDEXED__core__v2__" + key.replace("_", "__", 1)
            if key.startswith("storage_"):
                env = "INDEXED__core__v2__storage__" + key.removeprefix("storage_")
            elif key.startswith("embedding_"):
                env = "INDEXED__core__v2__embedding__" + key.removeprefix("embedding_")
            if value is None:
                monkeypatch.delenv(env, raising=False)
            else:
                monkeypatch.setenv(env, value)
        reload()
        from indexed.config import get_config

        register_app_config(get_config())

    apply()
    yield apply
    reload()


def _cfg(name: str) -> SourceConfig:
    return SourceConfig(name=name, type="localFiles", base_url_or_path="/corpus")


def _create(base: Path, name: str = "c", docs: list | None = None) -> None:
    ingestion.create(
        [_cfg(name)],
        connector_factory=make_connector_factory(docs or DOCS),
        collections_path=str(base),
    )


def _search(base: Path, query: str = "penguins", **kwargs) -> dict:
    return retrieval.search(query, collections_path=str(base), **kwargs)["c"]


def _manifest(base: Path) -> dict:
    return json.loads((base / "c" / "manifest.json").read_text())


def _remote_embedding(configure, provider: FakeProvider) -> None:
    configure(
        embedding_provider="openai",
        embedding_base_url=provider.url,
        embedding_model_name="fake-embed",
    )


# ── config ────────────────────────────────────────────────────────────────


def test_defaults_are_local() -> None:
    assert CoreV2EmbeddingConfig().provider == "local"
    assert CoreV2StorageConfig().vector_store == "simple"


@pytest.mark.parametrize(
    "model, values",
    [
        (CoreV2EmbeddingConfig, {"api_key": "sk-x"}),
        (CoreV2StorageConfig, {"password": "x"}),
        (CoreV2StorageConfig, {"url": "postgresql://u:secret@host/db"}),
        (CoreV2EmbeddingConfig, {"base_url": "https://u:secret@host/v1"}),
        (CoreV2EmbeddingConfig, {"provider": "nope"}),
        (CoreV2EmbeddingConfig, {"provider": "openai"}),
        (CoreV2EmbeddingConfig, {"base_url": "https://host/v1"}),
        (CoreV2StorageConfig, {"vector_store": "nope"}),
        (CoreV2StorageConfig, {"vector_store": "pgvector"}),
        (CoreV2StorageConfig, {"vector_store": "weaviate"}),
        (CoreV2StorageConfig, {"vector_store": "weaviate", "url": "http://h/path"}),
        (CoreV2StorageConfig, {"vector_store": "milvus", "url": "tcp://h:19530"}),
        (CoreV2StorageConfig, {"vector_store": "weaviate", "url": "grpc://h:50051"}),
    ],
)
def test_config_rejects(model, values) -> None:
    with pytest.raises(ValueError):
        model(**values)


def test_openai_key_never_goes_to_a_custom_endpoint(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.delenv("INDEXED_EMBEDDING_API_KEY", raising=False)
    assert egress.embedding_api_key("https://api.openai.com/v1") == "sk-openai"
    assert egress.embedding_api_key("https://proxy.example/v1") is None
    monkeypatch.setenv("INDEXED_EMBEDDING_API_KEY", "mine")
    assert egress.embedding_api_key("https://proxy.example/v1") == "mine"


@pytest.mark.parametrize(
    "url, warns",
    [
        ("https://api.example/v1", True),
        ("http://localhost:11434/v1", False),
        ("http://127.0.0.1:6333", False),
    ],
)
def test_notice_only_when_content_leaves_the_machine(url, warns) -> None:
    seen: list[str] = []
    sink = logger.add(seen.append, level="WARNING", format="{message}")
    egress._announced.clear()
    try:
        egress.announce(url, "text")
        egress.announce(url, "text")
    finally:
        logger.remove(sink)
    assert len(seen) == int(warns)


@pytest.mark.parametrize(
    "key", ["core.v2.embedding.api_key", "core.v2.storage.password"]
)
def test_config_set_refuses_backend_keys(key, configure) -> None:
    from typer.testing import CliRunner

    from indexed.config import get_config
    from indexed.config.cli import app

    result = CliRunner().invoke(app, ["set", key, "sk-secret"])

    assert result.exit_code == 1
    assert "sk-secret" not in result.output
    path = get_config().store.resolved_config_path()
    assert not path.exists() or "sk-secret" not in path.read_text()


# ── remote embeddings ─────────────────────────────────────────────────────


def test_remote_embeddings_round_trip(tmp_path, configure, provider) -> None:
    _remote_embedding(configure, provider)
    _create(tmp_path)

    embedding = _manifest(tmp_path)["engine"]["embedding"]
    assert embedding == {
        "provider": "openai",
        "model": "fake-embed",
        "dimension": 16,
        "baseUrl": provider.url,
    }
    assert _search(tmp_path)["results"][0]["id"] == "docs/alpha.md"
    assert "OPENAI" not in "".join(provider.auth)


def test_remote_collection_needs_current_opt_in(tmp_path, configure, provider) -> None:
    _remote_embedding(configure, provider)
    _create(tmp_path)
    configure(
        embedding_provider=None, embedding_base_url=None, embedding_model_name=None
    )
    sent = len(provider.inputs)

    assert "core.v2.embedding" in _search(tmp_path)["error"]
    with pytest.raises(BackendError):
        ingestion.update(
            [_cfg("c")],
            collections_path=str(tmp_path),
            manifest_factory=make_update_manifest_factory(
                [make_doc("docs/new.md", ["secret"])]
            ),
        )
    assert len(provider.inputs) == sent


def test_changed_dimension_is_an_error(tmp_path, configure, provider) -> None:
    _remote_embedding(configure, provider)
    _create(tmp_path)
    provider.width = 32

    assert "dimension" in _search(tmp_path)["error"]
    with pytest.raises(BackendError, match="dimension"):
        ingestion.update(
            [_cfg("c")],
            collections_path=str(tmp_path),
            manifest_factory=make_update_manifest_factory(
                [make_doc("docs/new.md", ["more"])]
            ),
        )


def test_default_manifest_is_unchanged(tmp_path, configure) -> None:
    with mock_embedding():
        _create(tmp_path)
    engine = _manifest(tmp_path)["engine"]
    assert engine["vectorStore"] == "simple"
    assert "store" not in engine
    assert "baseUrl" not in engine["embedding"]


# ── embedded Qdrant ───────────────────────────────────────────────────────


def test_embedded_qdrant_create_search_update_remove(tmp_path, configure) -> None:
    configure(storage_vector_store="qdrant")
    with mock_embedding():
        _create(tmp_path)
        assert _manifest(tmp_path)["engine"]["vectorStore"] == "qdrant"
        assert (tmp_path / "c" / "storage" / "qdrant").is_dir()
        for ranking in ("dense", "hybrid"):
            ids = [r["id"] for r in _search(tmp_path, ranking=ranking)["results"]]
            assert sorted(ids) == ["docs/alpha.md", "docs/beta.md"]

        # The collection keeps its store even when the config changes back.
        configure(storage_vector_store=None)
        ingestion.update(
            [_cfg("c")],
            collections_path=str(tmp_path),
            manifest_factory=make_update_manifest_factory(
                [make_doc("docs/gamma.md", ["seals swim"])],
                deletions=["docs/beta.md"],
            ),
        )
        ids = [r["id"] for r in _search(tmp_path)["results"]]
        assert sorted(ids) == ["docs/alpha.md", "docs/gamma.md"]

        services.clear(["c"], collections_path=str(tmp_path))
    assert not (tmp_path / "c").exists()


def test_store_that_lost_vectors_is_an_error(tmp_path, configure) -> None:
    import shutil

    configure(storage_vector_store="qdrant")
    with mock_embedding():
        _create(tmp_path)
        shutil.rmtree(tmp_path / "c" / "storage" / "qdrant")
        assert "rebuild" in _search(tmp_path)["error"].lower()


def test_remote_store_receives_no_text_or_paths(tmp_path, configure) -> None:
    configure(storage_vector_store="qdrant")
    with mock_embedding():
        _create(tmp_path)
    ref = _manifest(tmp_path)["engine"]["store"]
    client = QdrantClient(path=str(tmp_path / "c" / "storage" / "qdrant"))
    points, _ = client.scroll(ref["name"], limit=10)
    client.close()
    payload = json.dumps([p.payload for p in points])
    assert "penguins" not in payload and "docs/" not in payload


def test_unknown_recorded_store_still_fails(tmp_path, configure) -> None:
    from indexed.core.errors import UnknownVectorStoreError
    from indexed.core.v2.manifest import V2Manifest
    from indexed.core.v2.stores import load_search_data

    with mock_embedding():
        _create(tmp_path)
    raw = _manifest(tmp_path)
    raw["engine"]["vectorStore"] = "nonexistent-store"
    with pytest.raises(UnknownVectorStoreError):
        load_search_data(tmp_path / "c" / "storage", V2Manifest.from_disk(raw))


def test_checkout_collections_refuse_remote_stores(tmp_path, configure) -> None:
    configure(storage_vector_store="qdrant", storage_url="http://127.0.0.1:1")
    with mock_embedding(), pytest.raises(BackendError, match="checkout"):
        _create(tmp_path / ".checkout-abc")


def test_shared_worker_skips_other_backends(tmp_path, configure) -> None:
    from indexed.core.runtime_search import _matches_model

    configure(storage_vector_store="qdrant")
    with mock_embedding():
        _create(tmp_path)
    model = CoreV2EmbeddingConfig().model_name
    assert not _matches_model(tmp_path / "c" / "manifest.json", model)


# ── embedded Milvus Lite ──────────────────────────────────────────────────

EMBEDDED = [("milvus", "milvus.db")]


@pytest.mark.parametrize("store, path", EMBEDDED)
def test_embedded_store_create_search_update_remove(
    tmp_path, configure, store, path
) -> None:
    with mock_embedding():
        _create(tmp_path / "plain")
        plain = _scores(tmp_path / "plain")
        configure(storage_vector_store=store)
        _create(tmp_path)
        assert _manifest(tmp_path)["engine"]["vectorStore"] == store
        assert (tmp_path / "c" / "storage" / path).exists()
        # The same cosine as the local store, whatever the server calls a score.
        assert _scores(tmp_path) == pytest.approx(plain, abs=1e-5)

        configure(storage_vector_store=None)
        ingestion.update(
            [_cfg("c")],
            collections_path=str(tmp_path),
            manifest_factory=make_update_manifest_factory(
                [make_doc("docs/gamma.md", ["seals swim"])],
                deletions=["docs/beta.md"],
            ),
        )
        # The swapped-in directory is read, not a handle on the old one.
        ids = [r["id"] for r in _search(tmp_path)["results"]]
        assert sorted(ids) == ["docs/alpha.md", "docs/gamma.md"]

        services.clear(["c"], collections_path=str(tmp_path))
    assert not (tmp_path / "c").exists()


def _scores(base: Path) -> list[float]:
    """Cosine of each chunk to one query, as the collection's store reports it."""
    from indexed.core.v2.manifest import V2Manifest
    from indexed.core.v2.stores import load_search_data

    manifest = V2Manifest.from_disk(_manifest(base))
    storage = base / "c" / "storage"
    chunks, ids, vectors = load_search_data(storage, manifest)
    query = _vector("penguins migrate", manifest.engine.embedding.dimension)
    if manifest.engine.vector_store == "simple":
        import numpy as np

        matrix = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
        found = matrix @ (np.array(query) / np.linalg.norm(query))
        return sorted((float(s) for s in found), reverse=True)
    hits = backends.search(manifest, storage, query, ids, len(ids))
    return [score for _, score in hits]


@pytest.mark.parametrize("store", ["milvus"])
def test_embedded_store_returns_ten_thousand_hits(tmp_path, store) -> None:
    """Search asks a store for up to 10000."""
    import random

    rng = random.Random(1)
    vectors = {f"n{i}": [rng.gauss(0, 1) for _ in range(8)] for i in range(10_500)}
    ref = backends.fresh_ref(None)

    backends.publish(store, ref, tmp_path, vectors, 8)

    with backends.BACKENDS[store].open(ref, tmp_path, 8) as opened:
        from llama_index.core.vector_stores.types import VectorStoreQuery

        found = opened.query(
            VectorStoreQuery(query_embedding=vectors["n0"], similarity_top_k=10_000)
        )
    assert len(found.ids) == 10_000


@pytest.mark.parametrize("store, path", EMBEDDED)
def test_embedded_store_that_lost_vectors_is_an_error(
    tmp_path, configure, store, path
) -> None:
    import shutil

    configure(storage_vector_store=store)
    with mock_embedding():
        _create(tmp_path)
        shutil.rmtree(tmp_path / "c" / "storage" / path)
        assert "rebuild" in _search(tmp_path)["error"].lower()


@pytest.mark.parametrize("store", ["milvus", "weaviate"])
def test_publish_errors_are_backend_errors_without_keys(
    tmp_path, monkeypatch, store
) -> None:
    monkeypatch.setenv("INDEXED_MILVUS_TOKEN", "root:hunter2")
    monkeypatch.setenv("INDEXED_WEAVIATE_API_KEY", "hunter2")

    def boom(*args):
        raise RuntimeError("refused root:hunter2 / hunter2")

    monkeypatch.setitem(backends.BACKENDS, store, backends.Backend(boom, boom))

    with pytest.raises(BackendError, match=store) as raised:
        backends.publish(store, backends.fresh_ref(None), tmp_path, {"a": [1.0]}, 1)

    assert "hunter2" not in str(raised.value)


def test_embedded_milvus_without_milvus_lite_says_so(tmp_path, monkeypatch) -> None:
    import importlib.util

    find = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name == "milvus_lite" else find(name, *a),
    )
    with pytest.raises(BackendError, match="core.v2.storage.url"):
        backends.publish(
            "milvus", backends.fresh_ref(None), tmp_path, {"a": [1.0, 0.0]}, 2
        )


# ── live servers (opt-in) ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "store, variable",
    [
        ("qdrant", "INDEXED_TEST_QDRANT_URL"),
        ("pgvector", "INDEXED_TEST_PGVECTOR_URL"),
        ("milvus", "INDEXED_TEST_MILVUS_URL"),
        ("weaviate", "INDEXED_TEST_WEAVIATE_URL"),
    ],
)
def test_live_server_round_trip(tmp_path, configure, store, variable) -> None:
    url = os.environ.get(variable)
    if not url:
        pytest.skip(f"{variable} is not set")
    configure(storage_vector_store=store, storage_url=url)
    with mock_embedding():
        _create(tmp_path)
        first = _manifest(tmp_path)["engine"]["store"]["name"]
        ids = [r["id"] for r in _search(tmp_path)["results"]]
        assert sorted(ids) == ["docs/alpha.md", "docs/beta.md"]
        configure(storage_vector_store=None, storage_url=None)
        _create(tmp_path / "plain")
        configure(storage_vector_store=store, storage_url=url)
        assert _scores(tmp_path) == pytest.approx(_scores(tmp_path / "plain"), abs=1e-5)
        ingestion.update(
            [_cfg("c")],
            collections_path=str(tmp_path),
            manifest_factory=make_update_manifest_factory(
                [], deletions=["docs/beta.md"]
            ),
        )
        assert _manifest(tmp_path)["engine"]["store"]["name"] != first
        assert [r["id"] for r in _search(tmp_path)["results"]] == ["docs/alpha.md"]

        configure(storage_vector_store=None, storage_url=None)
        assert "core.v2.storage" in _search(tmp_path)["error"]
        configure(storage_vector_store=store, storage_url=url)
        services.clear(["c"], collections_path=str(tmp_path))
