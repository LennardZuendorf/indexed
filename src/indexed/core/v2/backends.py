"""External vector stores. A new store is one entry in ``BACKENDS``.

The local collection stays the source of truth; a store is only its search index.
It receives a UUID per chunk and the vector, never text, paths or metadata. Every
build publishes a new remote collection, so a failed one leaves the old intact.
Integrations come from optional extras and are imported on use.
"""

from __future__ import annotations

import re
import importlib.util
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ContextManager, Generator, Mapping
from urllib.parse import parse_qs, urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

from loguru import logger

from indexed.core.errors import BackendError
from indexed.core.v2 import egress

if TYPE_CHECKING:
    from indexed.core.v2.manifest import V2Manifest, V2StoreRef


@dataclass(frozen=True)
class Backend:
    #: ``(ref, storage_dir, dimension)`` → a LlamaIndex vector store.
    open: Callable[["V2StoreRef", Path, int], ContextManager[Any]]
    #: Delete a remote collection.
    drop: Callable[["V2StoreRef"], None]


def _missing(store: str, exc: ImportError) -> BackendError:
    return BackendError(
        f"Vector store {store!r} needs an extra: install indexed-sh[{store}]."
    )


def _qdrant_client(ref: "V2StoreRef", storage_dir: Path | None) -> Any:
    try:
        from qdrant_client import QdrantClient
    except ImportError as exc:
        raise _missing("qdrant", exc) from exc
    if ref.url:
        return QdrantClient(
            url=ref.url, api_key=os.environ.get("INDEXED_QDRANT_API_KEY")
        )
    return QdrantClient(path=str(storage_dir / "qdrant") if storage_dir else None)


@contextmanager
def _qdrant(
    ref: "V2StoreRef", storage_dir: Path, dimension: int
) -> Generator[Any, None, None]:
    try:
        from llama_index.vector_stores.qdrant import QdrantVectorStore
    except ImportError as exc:
        raise _missing("qdrant", exc) from exc
    client = _qdrant_client(ref, storage_dir)
    try:
        yield QdrantVectorStore(collection_name=ref.name, client=client)
    finally:
        client.close()


def _qdrant_drop(ref: "V2StoreRef") -> None:
    client = _qdrant_client(ref, None)
    try:
        client.delete_collection(ref.name)
    finally:
        client.close()


def _pg_url(ref: "V2StoreRef", driver: str) -> str:
    from sqlalchemy.engine import make_url

    url = make_url(ref.url or "").set(drivername=f"postgresql+{driver}")
    password = os.environ.get("INDEXED_PGVECTOR_PASSWORD")
    if password:
        url = url.set(password=password)
    return url.render_as_string(hide_password=False)


@contextmanager
def _pgvector(
    ref: "V2StoreRef", storage_dir: Path, dimension: int
) -> Generator[Any, None, None]:
    try:
        from llama_index.vector_stores.postgres import PGVectorStore
    except ImportError as exc:
        raise _missing("pgvector", exc) from exc
    store = PGVectorStore.from_params(
        connection_string=_pg_url(ref, "psycopg2"),
        async_connection_string=_pg_url(ref, "asyncpg"),
        table_name=ref.name,
        embed_dim=dimension,
    )
    try:
        yield store
    finally:
        engine = getattr(store, "_engine", None)
        if engine is not None:
            engine.dispose()


def _pgvector_drop(ref: "V2StoreRef") -> None:
    try:
        from sqlalchemy import create_engine, text
    except ImportError as exc:
        raise _missing("pgvector", exc) from exc
    if not ref.name.replace("_", "").isalnum():
        raise BackendError(f"Unexpected table name {ref.name!r}.")
    engine = create_engine(_pg_url(ref, "psycopg2"))
    try:
        with engine.begin() as connection:
            # PGVectorStore prefixes its tables with ``data_``.
            connection.execute(text(f'DROP TABLE IF EXISTS "data_{ref.name}"'))
    finally:
        engine.dispose()


@contextmanager
def _without_dotenv() -> Generator[None, None, None]:
    """pymilvus calls ``load_dotenv()`` on import, which reads a repo's .env."""
    before = os.environ.get("PYTHON_DOTENV_DISABLED")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    try:
        yield
    finally:
        if before is None:
            del os.environ["PYTHON_DOTENV_DISABLED"]
        else:
            os.environ["PYTHON_DOTENV_DISABLED"] = before


def _milvus_options(ref: "V2StoreRef", uri: str) -> dict[str, Any]:
    token = os.environ.get("INDEXED_MILVUS_TOKEN", "") if ref.url else ""
    # A dedicated connection really closes; pooled ones outlive the client.
    return {"uri": uri, "token": token, "dedicated": True}


@contextmanager
def _milvus(
    ref: "V2StoreRef", storage_dir: Path, dimension: int
) -> Generator[Any, None, None]:
    try:
        with _without_dotenv():
            from llama_index.vector_stores.milvus import MilvusVectorStore
    except ImportError as exc:
        raise _missing("milvus", exc) from exc
    if not ref.url and importlib.util.find_spec("milvus_lite") is None:
        raise BackendError(
            "Embedded Milvus needs Milvus Lite, which has no Windows wheel. "
            "Set core.v2.storage.url to a Milvus or Zilliz server."
        )
    uri = ref.url or str(storage_dir / "milvus.db")
    try:
        store = MilvusVectorStore(
            **_milvus_options(ref, uri),
            collection_name=ref.name,
            dim=dimension,
            similarity_metric="cosine",
            consistency_level="Strong",
            use_async_client=False,
        )
        try:
            # A restarted server leaves an existing collection released.
            store.client.load_collection(ref.name)
            yield store
        finally:
            store.client.close()
    finally:
        # The Lite server holds the directory, which a rebuild swaps out.
        lite = sys.modules.get("milvus_lite.server_manager")
        if not ref.url and lite is not None:
            lite.server_manager_instance.release_server(uri)


def _milvus_drop(ref: "V2StoreRef") -> None:
    try:
        with _without_dotenv():
            from pymilvus import MilvusClient
    except ImportError as exc:
        raise _missing("milvus", exc) from exc
    client = MilvusClient(**_milvus_options(ref, ref.url or ""))
    try:
        client.drop_collection(ref.name)
    finally:
        client.close()


def _weaviate_client(ref: "V2StoreRef") -> Any:
    try:
        import weaviate
        from weaviate.classes.init import Auth
    except ImportError as exc:
        raise _missing("weaviate", exc) from exc
    parts = urlsplit(ref.url or "")
    host, secure = parts.hostname or "", parts.scheme == "https"
    cloud = host.endswith((".weaviate.cloud", ".weaviate.network"))
    grpc_host = host
    if host.endswith(".weaviate.network"):
        grpc_host = host.replace(".", ".grpc.", 1)
    elif cloud:
        grpc_host = f"grpc-{host}"
    grpc_port = parse_qs(parts.query).get("grpc_port", [443 if cloud else 50051])[0]
    key = os.environ.get("INDEXED_WEAVIATE_API_KEY")
    return weaviate.connect_to_custom(
        http_host=host,
        http_port=parts.port or (443 if secure else 80),
        http_secure=secure,
        grpc_host=grpc_host,
        grpc_port=int(grpc_port),
        grpc_secure=secure,
        auth_credentials=Auth.api_key(key) if key else None,
        # The init checks ask pypi.org for the newest client version.
        skip_init_checks=True,
    )


def _weaviate_name(ref: "V2StoreRef") -> str:
    """Weaviate class names start with a capital."""
    return ref.name[:1].upper() + ref.name[1:]


class _Weaviate:
    """Writes through LlamaIndex; its query cannot recover the distance."""

    def __init__(self, client: Any, name: str) -> None:
        self.client, self.name = client, name

    def add(self, nodes: list[Any]) -> None:
        from llama_index.vector_stores.weaviate import WeaviateVectorStore

        store = WeaviateVectorStore(weaviate_client=self.client, index_name=self.name)
        store.add(nodes)
        # The batch records failures instead of raising them.
        failed = self.client.batch.failed_objects
        if failed:
            raise BackendError(
                f"weaviate rejected {len(failed)} vectors: {_scrub(failed[0].message)}"
            )

    def query(self, request: Any) -> Any:
        from llama_index.core.vector_stores.types import VectorStoreQueryResult
        from weaviate.classes.query import MetadataQuery

        found = self.client.collections.get(self.name).query.near_vector(
            request.query_embedding,
            limit=request.similarity_top_k,
            return_metadata=MetadataQuery(distance=True),
            return_properties=[],
        )
        return VectorStoreQueryResult(
            ids=[str(o.uuid) for o in found.objects],
            similarities=[1 - o.metadata.distance for o in found.objects],
        )


@contextmanager
def _weaviate(
    ref: "V2StoreRef", storage_dir: Path, dimension: int
) -> Generator[Any, None, None]:
    try:
        from llama_index.vector_stores.weaviate import (  # noqa: F401
            WeaviateVectorStore,
        )
    except ImportError as exc:
        raise _missing("weaviate", exc) from exc
    client = _weaviate_client(ref)
    try:
        yield _Weaviate(client, _weaviate_name(ref))
    finally:
        client.close()


def _weaviate_drop(ref: "V2StoreRef") -> None:
    client = _weaviate_client(ref)
    try:
        client.collections.delete(_weaviate_name(ref))
    finally:
        client.close()


BACKENDS: dict[str, Backend] = {
    "qdrant": Backend(_qdrant, _qdrant_drop),
    "pgvector": Backend(_pgvector, _pgvector_drop),
    "milvus": Backend(_milvus, _milvus_drop),
    "weaviate": Backend(_weaviate, _weaviate_drop),
}


def point_id(node_id: str) -> str:
    """The opaque id a chunk has in a store (Qdrant accepts only UUIDs)."""
    return str(uuid5(NAMESPACE_URL, node_id))


_OWN_NAME = re.compile(r"indexed_[0-9a-f]{32}")


def fresh_ref(url: str | None) -> "V2StoreRef":
    from indexed.core.v2.manifest import V2StoreRef

    return V2StoreRef(url=url, name=f"indexed_{uuid4().hex}")


def refuse_in_checkout(url: str | None, collection_dir: Path) -> None:
    """Checkout generations would share and then delete one remote collection."""
    if url and any(p.startswith(".checkout-") for p in collection_dir.parts):
        raise BackendError(
            "A vector store server cannot back a checkout-managed collection. "
            "Unset core.v2.storage.url or use vector_store simple."
        )


def new_ref(kind: str, url: str | None, collection_dir: Path) -> "V2StoreRef | None":
    if kind == "simple":
        return None
    refuse_in_checkout(url, collection_dir)
    return fresh_ref(url)


_SECRETS = (
    "INDEXED_QDRANT_API_KEY",
    "INDEXED_PGVECTOR_PASSWORD",
    "INDEXED_MILVUS_TOKEN",
    "INDEXED_WEAVIATE_API_KEY",
)


def _scrub(exc: object) -> str:
    """A store's error text without the user's key or password."""
    text = str(exc)
    for name in _SECRETS:
        secret = os.environ.get(name)
        if secret:
            # A Milvus token may be user:password.
            for part in (secret, secret.partition(":")[2]):
                text = text.replace(part, "***") if part else text
    return text


def publish(
    kind: str,
    ref: "V2StoreRef",
    storage_dir: Path,
    vectors: Mapping[str, list[float]],
    dimension: int,
) -> None:
    from llama_index.core.schema import TextNode

    if not vectors:
        return
    if ref.url:
        egress.announce(ref.url, "chunk vectors")
    nodes = [
        TextNode(id_=point_id(node_id), text="", embedding=list(vector))
        for node_id, vector in vectors.items()
    ]
    try:
        with BACKENDS[kind].open(ref, storage_dir, dimension) as store:
            store.add(nodes)
    except BackendError:
        raise
    except Exception as exc:
        raise BackendError(f"{kind} write failed: {_scrub(exc)}") from exc


def search(
    manifest: "V2Manifest",
    storage_dir: Path,
    query_vector: list[float],
    node_ids: list[str],
    limit: int,
) -> list[tuple[str, float]]:
    """``(node id, cosine)`` of the ``limit`` nearest chunks, ties by node id."""
    from llama_index.core.vector_stores.types import VectorStoreQuery

    kind, ref = manifest.engine.vector_store, manifest.engine.store
    if ref is None:
        raise BackendError(f"Manifest records {kind!r} without its location.")
    egress.authorize_store(kind, ref.url)
    if ref.url:
        egress.announce(ref.url, "query vectors")
    wanted = min(limit, len(node_ids))
    request = VectorStoreQuery(query_embedding=query_vector, similarity_top_k=wanted)
    local = {point_id(node_id): node_id for node_id in node_ids}
    try:
        with BACKENDS[kind].open(
            ref, storage_dir, manifest.engine.embedding.dimension
        ) as store:
            found = store.query(request)
        hits = [
            (local[str(identifier)], float(score))
            for identifier, score in zip(found.ids or [], found.similarities or [])
        ]
    except BackendError:
        raise
    except KeyError as exc:
        raise BackendError(f"{kind} holds unknown vectors; rebuild it.") from exc
    except ValueError as exc:
        raise BackendError(f"{kind} query failed: {_scrub(exc)}. Rebuild it.") from exc
    except Exception as exc:
        raise BackendError(f"{kind} query failed: {_scrub(exc)}") from exc
    if len(hits) < wanted:
        raise BackendError(
            f"{kind} returned {len(hits)} of {wanted} vectors. Rebuild the "
            "collection with `indexed index create`."
        )
    return sorted(hits, key=lambda hit: (-hit[1], hit[0]))


def remote_ref(collection_dir: Path) -> "tuple[str, V2StoreRef] | None":
    """The server-side collection a collection directory points at, if any."""
    from indexed.core.v2.manifest import V2Manifest

    try:
        raw = json.loads((collection_dir / "manifest.json").read_text("utf-8"))
        engine = V2Manifest.from_disk(raw).engine
    except OSError, ValueError:
        return None
    if engine.store is None or not engine.store.url:
        return None
    return engine.vector_store, engine.store


def drop_remote(kind: str, ref: "V2StoreRef") -> None:
    """Best effort: a stranded remote collection must not block a local change."""
    # The name comes from a manifest a repository can ship, so drop only our own.
    if not _OWN_NAME.fullmatch(ref.name):
        logger.warning(f"Not dropping {ref.name}: indexed did not create that name.")
        return
    try:
        egress.authorize_store(kind, ref.url)
        BACKENDS[kind].drop(ref)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Left {ref.name} behind in {kind} at {ref.url}: {_scrub(exc)}")
