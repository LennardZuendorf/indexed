"""System smoke: MCP v2 search driven OUT-OF-PROCESS over real stdio
(core-v2/8, R4 + tech.md "MCP: v2 e2e MUST run out-of-process").

The in-process FastMCP client + llama-index + torch SEGFAULTS (exit 139 —
verified in PR #86 and recorded in tech.md/research.md), so this test spawns the
installed ``indexed-mcp`` server as a separate subprocess over stdio. The
tests drive search and expand with the low-level MCP client and compare the
results with the installed CLI.

Storage: the collection lives in an isolated GLOBAL store (``$HOME/.indexed``),
``indexed.toml`` at the repository root selects it, and the client advertises
that repository as its MCP root — so the server resolves the request's scope on
the call itself (#345) rather than from its working directory.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Iterator

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.config import reload as reload_config
from tests.conftest import model_available

runner = CliRunner()

COLLECTION = "mcp-v2-net"
NEEDLE_QUERY = "penguin migration survey along the Antarctic coastline"


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point global storage (``~/.indexed``) at ``tmp_path/home`` (cf. #112)."""
    # Honour an explicit cache setting; only fall back to the default location.
    real_hf_home = Path(
        os.environ.get("HF_HOME") or Path(os.environ["HOME"]) / ".cache" / "huggingface"
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HF_HOME", str(real_hf_home))
    monkeypatch.setenv(
        "SENTENCE_TRANSFORMERS_HOME",
        os.environ.get("SENTENCE_TRANSFORMERS_HOME") or str(real_hf_home / "hub"),
    )
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    monkeypatch.setenv("TQDM_DISABLE", "1")
    monkeypatch.setattr(Path, "home", lambda: home)
    reload_config()
    yield home
    reload_config()


def _define(repo: Path, *names: str) -> Path:
    """Write the workspace definition selecting ``names`` from the global store."""
    entries = ", ".join(f'"{name}"' for name in names)
    path = repo / "indexed.toml"
    path.write_text(
        f"version = 1\n\n[collections]\nuse = [{entries}]\n", encoding="utf-8"
    )
    return path


def _roots_callback(*repos: Path):
    """Advertise ``repos`` as the client's MCP roots (declares the capability)."""
    from mcp.types import FileUrl, ListRootsResult, Root

    async def callback(_context):
        return ListRootsResult(
            roots=[
                Root(uri=FileUrl(repo.resolve().as_uri()), name=repo.name)
                for repo in repos
            ]
        )

    return callback


def _extract_payload(result) -> dict:
    """Pull the tool's dict result out of an MCP ``CallToolResult``."""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        # FastMCP wraps a bare dict return under a "result" key when it is not a
        # declared object schema; unwrap either shape.
        return structured.get("result", structured)
    content = getattr(result, "content", None) or []
    for block in content:
        text = getattr(block, "text", None)
        if text:
            return json.loads(text)
    raise AssertionError(f"no parseable payload in MCP result: {result!r}")


def _installed_cli(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [
            str(Path(sys.executable).with_name("indexed")),
            "--log-level",
            "ERROR",
            "index",
            *args,
        ],
        cwd=repo,
        env={**os.environ, "COLUMNS": "160"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@asynccontextmanager
async def _mcp_session(repo: Path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=str(Path(sys.executable).with_name("indexed-mcp")),
        args=["run", "--no-banner"],
        cwd=str(repo),
        env={**os.environ, "TQDM_DISABLE": "1"},
    )
    # Generous read timeout: the FIRST v2 search loads the embedding model in the
    # server subprocess (a few seconds), well within this bound.
    async with stdio_client(params) as (read, write):
        async with ClientSession(
            read,
            write,
            list_roots_callback=_roots_callback(repo),
            read_timeout_seconds=timedelta(seconds=120),
        ) as session:
            await session.initialize()
            yield session


async def _tool(session, name: str, **kwargs) -> dict:
    result = await session.call_tool(name, kwargs)
    assert not result.isError, result
    return _extract_payload(result)


async def _search_mcp(repo: Path, query: str) -> dict:
    async with _mcp_session(repo) as session:
        return await _tool(session, "search", query=query)


@pytest.mark.skipif(
    not model_available(),
    reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
)
def test_mcp_v2_search_out_of_process(
    tmp_path: Path,
    isolated_home: Path,
    files_corpus: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)

    # Create the v2 collection in-process (fast); the subprocess only reads it.
    # No ``--local``: with no local ``.indexed`` here, the global store is used.
    created = runner.invoke(
        app,
        [
            "--engine",
            "v2",
            "--log-level",
            "ERROR",
            "create",
            "files",
            "--collection",
            COLLECTION,
            "--path",
            str(files_corpus),
            "--no-cache",
        ],
    )
    assert created.exit_code == 0, created.stdout + created.stderr
    collections_dir = isolated_home / ".indexed" / "data" / "collections"
    manifest = json.loads((collections_dir / COLLECTION / "manifest.json").read_text())
    assert manifest["version"] == "2", "collection must be a v2 collection"

    # The definition selects it from the global store; the client's root is the
    # repository that carries the definition.
    _define(repo, COLLECTION)

    payload = asyncio.run(_search_mcp(repo, NEEDLE_QUERY))

    results = payload.get("documents") or []
    assert results, f"MCP v2 search returned no results: {payload!r}"
    top = results[0]
    assert top["id"].endswith("needle.txt"), (
        f"expected needle.txt as top MCP v2 hit, got {top['id']!r}"
    )
    assert top["collection"] == COLLECTION
    assert top["source_type"] == "localFiles"
    assert "penguin" in top["hits"][0]["text"].lower()


EXACT_QUERY = "What changed in Rivet v0.3.2?"
EXACT_DOCUMENT = "rivet-v0.3.2.md"
DEFINITION = "# Rivet v0.3.2 release\nThis release fixes signature verification."
DECOY = "rivet-v0.3.2.1.md"
MENTION = "history.md"
GUIDE = "deployment.md"
EXACT_COLLECTION = "release"
SECOND_COLLECTION = "reference"
LOCATOR = {"kind": "line_span", "start_line": 8, "end_line": 9}


def _write_scored_collection(
    base: Path, name: str, rows: list[tuple[str, list[tuple[str, float]]]], query_vector
) -> None:
    """Persist real v2 nodes with prescribed cosine scores for EXACT_QUERY."""
    import numpy as np
    from llama_index.core import VectorStoreIndex
    from llama_index.core.embeddings import MockEmbedding

    from indexed.core.v2.adapter import to_nodes
    from indexed.core.v2.config_models import CoreV2EmbeddingConfig
    from indexed.core.v2.manifest import V2Manifest
    from indexed.core.v2.stores import new_storage_context, persist
    from indexed.protocols.models import ReaderDetails

    orthogonal = np.zeros_like(query_vector)
    axis = int(np.argmin(np.abs(query_vector)))
    orthogonal[axis] = 1
    orthogonal -= query_vector[axis] * query_vector
    orthogonal /= np.linalg.norm(orthogonal)

    nodes = []
    for doc_id, passages in rows:
        path = (base / doc_id).as_uri()
        doc = {
            "id": doc_id,
            "url": path,
            "chunks": [
                {
                    "indexedData": text,
                    "metadata": {"start_line": 7, "end_line": 8}
                    if text == DEFINITION
                    else {},
                }
                for text, _ in passages
            ],
        }
        for node, (_, cosine) in zip(to_nodes(doc, name), passages, strict=True):
            node.embedding = (
                cosine * query_vector + np.sqrt(1 - cosine**2) * orthogonal
            ).tolist()
            nodes.append(node)

    storage = new_storage_context()
    VectorStoreIndex(
        nodes,
        storage_context=storage,
        embed_model=MockEmbedding(embed_dim=len(query_vector)),
    )
    persist(storage, base / name / "storage")
    stamp = "2026-01-01T00:00:00Z"
    manifest = V2Manifest.new(
        collection_name=name,
        reader=ReaderDetails(type="localFiles", basePath=str(base)),
        embedding_model=CoreV2EmbeddingConfig().model_name,
        dimension=len(query_vector),
        created_time=stamp,
        updated_time=stamp,
        last_modified_document_time=stamp,
        number_of_documents=len(rows),
        number_of_chunks=len(nodes),
    )
    (base / name / "manifest.json").write_text(json.dumps(manifest.to_disk()))


def _require_cached_model(model: str, *additional_weights: str) -> None:
    from huggingface_hub import try_to_load_from_cache

    from indexed.core.v2.embedding.local import _hf_hub_cache_dir

    if not any(
        isinstance(
            try_to_load_from_cache(model, weight, cache_dir=_hf_hub_cache_dir()), str
        )
        for weight in ("model.safetensors", "pytorch_model.bin", *additional_weights)
    ):
        pytest.skip(f"Model weights not cached ({model})")


@pytest.fixture
def exact_query_vector(
    tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
):
    import numpy as np

    from indexed.core.v2.config_models import CoreV2EmbeddingConfig
    from indexed.core.v2.embedding.local import build_embed_model

    monkeypatch.chdir(tmp_path)
    config = CoreV2EmbeddingConfig()
    _require_cached_model(config.model_name, "onnx/model.onnx")
    embed = build_embed_model(config)
    query_vector = np.array(embed.get_query_embedding(EXACT_QUERY))
    return query_vector / np.linalg.norm(query_vector)


@pytest.fixture
def exact_scope(
    tmp_path: Path,
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    exact_query_vector,
) -> Path:
    base = isolated_home / ".indexed" / "data" / "collections"
    _write_scored_collection(
        base,
        EXACT_COLLECTION,
        [
            # The filename chunk also names the version, so it is lifted too.
            (EXACT_DOCUMENT, [(EXACT_DOCUMENT, 0.782), (DEFINITION, 0.732)]),
            (GUIDE, [("Deployment procedures for production workers.", 0.690)]),
            (
                DECOY,
                [("# Rivet v0.3.2.1 release\nReissues the Linux artifacts.", 0.674)],
            ),
            (
                MENTION,
                # Low enough that the version-literal lift stays under the guide.
                [("Earlier versions include Rivet v0.3.2 and Rivet v0.3.2.1.", 0.50)],
            ),
        ],
        exact_query_vector,
    )
    _write_scored_collection(
        base,
        SECOND_COLLECTION,
        [("changes.txt", [("Rivet v0.3.2 fixes signature verification.", 0.6)])],
        exact_query_vector,
    )

    repo = tmp_path / "repo"
    repo.mkdir()
    _define(repo, EXACT_COLLECTION)
    monkeypatch.chdir(repo)
    return repo


def _search_config(
    *, caps: int = 2, rerank: bool = False, ranking: str = "hybrid"
) -> None:
    config = Path.home() / ".indexed" / "config.toml"
    config.write_text(
        f"[core.v1.search]\nmax_docs = {caps}\nmax_chunks = {caps}\n"
        f'[core.v2.ranking]\nmode = "{ranking}"\n'
        f"[core.v2.rerank]\nenabled = {str(rerank).lower()}\n"
    )
    reload_config()


def _normalized(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key != "timing"}


def test_installed_exact_search_and_expand(exact_scope: Path) -> None:
    repo = exact_scope
    _search_config()
    payload = json.loads(_installed_cli(repo, "search", EXACT_QUERY, "--json"))
    assert [doc["id"] for doc in payload["documents"]] == [EXACT_DOCUMENT, GUIDE]
    assert [doc["score_kind"] for doc in payload["documents"]] == ["hybrid", "hybrid"]
    assert payload["counts"] == {"documents": 2, "hits": 2}
    assert [source["status"] for source in payload["sources"]] == ["ok"]
    first, second = [doc["hits"][0] for doc in payload["documents"]]
    assert (first["chunk"], first["locator"], first["text"]) == (1, LOCATOR, DEFINITION)
    assert first["score"] == pytest.approx(0.90, abs=0.005)
    assert second["score"] == pytest.approx(0.70, abs=0.005)
    assert first["score"] == first["relevance"]

    display = _installed_cli(repo, "search", EXACT_QUERY)
    assert display.index("fixes signature verification") < display.index(
        "Deployment procedures"
    )
    command = next(
        line
        for line in display.splitlines()
        if line.startswith("indexed index expand ")
    )
    _, _, *expand_args = shlex.split(command)
    assert expand_args[1] == first["ref"]
    expanded = json.loads(_installed_cli(repo, *expand_args, "--json"))
    anchor = next(chunk for chunk in expanded["chunks"] if chunk["role"] == "match")
    assert expanded["document"]["id"] == EXACT_DOCUMENT
    assert (anchor["chunk"], anchor["text"]) == (first["chunk"], first["text"])
    assert anchor["locator"] == {
        **first["locator"],
        "path": payload["documents"][0]["path"],
    }

    for flag in ("--compact", "--no-content"):
        compact = _installed_cli(repo, "search", EXACT_QUERY, flag)
        assert compact.index(EXACT_DOCUMENT) < compact.index(GUIDE)
        assert "fixes signature verification" not in compact

    floor = "0.92"
    fallback = json.loads(
        _installed_cli(repo, "search", EXACT_QUERY, "--json", "--min-relevance", floor)
    )
    assert fallback["counts"] == {"documents": 1, "hits": 1}
    name_hit = fallback["documents"][0]["hits"][0]
    assert name_hit["chunk"] == 0
    assert name_hit["score"] == pytest.approx(0.95, abs=0.005)
    rendered = _installed_cli(repo, "search", EXACT_QUERY, "--min-relevance", floor)
    assert "Matched by document name" in rendered
    assert "fixes signature verification" not in rendered

    async def verify_mcp() -> None:
        async with _mcp_session(repo) as session:
            answer = await _tool(session, "search", query=EXACT_QUERY)
            assert _normalized(answer) == _normalized(payload)
            mcp_ref = answer["documents"][0]["hits"][0]["ref"]
            assert await _tool(session, "expand", reference=mcp_ref) == expanded
            name_answer = await _tool(
                session, "search", query=EXACT_QUERY, min_relevance=float(floor)
            )
            assert _normalized(name_answer) == _normalized(fallback)
            identity_expansion = await _tool(
                session, "expand", reference=name_hit["ref"]
            )
            identity_anchor = next(
                chunk
                for chunk in identity_expansion["chunks"]
                if chunk["role"] == "match"
            )
            assert (identity_anchor["chunk"], identity_anchor["text"]) == (
                0,
                EXACT_DOCUMENT,
            )
            assert identity_expansion == json.loads(
                _installed_cli(repo, "expand", name_hit["ref"], "--json")
            )

    asyncio.run(verify_mcp())

    _search_config(caps=8)
    wide = json.loads(_installed_cli(repo, "search", EXACT_QUERY, "--json"))
    assert wide["documents"][0]["id"] == EXACT_DOCUMENT
    by_id = {doc["id"]: doc["hits"] for doc in wide["documents"]}
    assert wide["documents"][0]["hits"][0] == first
    assert first["score"] > max(by_id[DECOY][0]["score"], by_id[MENTION][0]["score"])
    assert _normalized(asyncio.run(_search_mcp(repo, EXACT_QUERY))) == _normalized(wide)


def test_installed_search_recovers_definition_beyond_dense_window(
    tmp_path: Path,
    isolated_home: Path,
    exact_query_vector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = isolated_home / ".indexed" / "data" / "collections"
    # Small batches of chunks avoid quadratic source-reference writes in LlamaIndex.
    background = [
        (
            f"background-{number:03d}.md",
            [("Unrelated deployment operations.", 0.75)] * 100,
        )
        for number in range(100)
    ]
    _write_scored_collection(
        base,
        EXACT_COLLECTION,
        [*background, (EXACT_DOCUMENT, [(DEFINITION, 0.73)])],
        exact_query_vector,
    )
    _define(tmp_path, EXACT_COLLECTION)
    monkeypatch.chdir(tmp_path)

    _search_config(caps=1, ranking="dense")
    dense = json.loads(_installed_cli(tmp_path, "search", EXACT_QUERY, "--json"))
    assert dense["counts"] == {"documents": 1, "hits": 1}
    (dense_doc,) = dense["documents"]
    assert dense_doc["id"].startswith("background-")
    assert dense_doc["hits"][0]["score"] == 0.75

    _search_config(caps=1)
    hybrid = json.loads(_installed_cli(tmp_path, "search", EXACT_QUERY, "--json"))
    assert [doc["id"] for doc in hybrid["documents"]] == [EXACT_DOCUMENT]
    assert hybrid["counts"] == {"documents": 1, "hits": 1}
    hit = hybrid["documents"][0]["hits"][0]
    assert hit["text"] == DEFINITION
    assert hit["locator"] == LOCATOR
    assert hit["score"] > dense_doc["hits"][0]["score"]

    display = _installed_cli(tmp_path, "search", EXACT_QUERY)
    assert "fixes signature verification" in display
    command = next(
        line
        for line in display.splitlines()
        if line.startswith("indexed index expand ")
    )
    _, _, *expand_args = shlex.split(command)
    assert expand_args[1] == hit["ref"]
    expanded = json.loads(_installed_cli(tmp_path, *expand_args, "--json"))
    assert expanded["chunks"][0]["text"] == DEFINITION
    assert {k: expanded["chunks"][0]["locator"][k] for k in LOCATOR} == LOCATOR

    async def verify_mcp() -> None:
        async with _mcp_session(tmp_path) as session:
            answer = await _tool(session, "search", query=EXACT_QUERY)
            assert _normalized(answer) == _normalized(hybrid)
            assert (
                await _tool(
                    session,
                    "expand",
                    reference=answer["documents"][0]["hits"][0]["ref"],
                )
                == expanded
            )

    asyncio.run(verify_mcp())


def test_installed_jira_description_keeps_its_ref_and_private_metadata(
    tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from indexed.connectors.jira.unified_jira_document_converter import (
        UnifiedJiraDocumentConverter,
    )
    from indexed.core.v2 import ingestion
    from indexed.core.v2.config_models import CoreV2EmbeddingConfig
    from indexed.protocols import SourceConfig
    from indexed.protocols.models import JIRA_DESCRIPTION_MARKER

    from tests.unit.indexed.core.v2._engine_helpers import make_connector_factory

    config = CoreV2EmbeddingConfig()
    _require_cached_model(config.model_name, "onnx/model.onnx")
    name = "jira-warehouse"
    issue = "WRH-298"
    base_url = "https://warehouse-tracker.test/work"
    description = "Scan the inbound pallet label before assigning a storage bay."
    raw = {
        "key": issue,
        "self": f"{base_url}/rest/api/2/issue/{issue}",
        "fields": {
            "summary": "Warehouse handling procedure",
            "description": description,
            "updated": "2026-01-01T00:00:00Z",
        },
    }
    fake = make_connector_factory([raw], {"type": "jira", "baseUrl": base_url})(None)
    converter = UnifiedJiraDocumentConverter()
    converter._parsing = SimpleNamespace(
        parse_bytes=lambda data, _filename: SimpleNamespace(
            chunks=[
                SimpleNamespace(
                    contextualized_text=data.decode("utf-8"),
                    metadata={"headings": ["Inbound pallets"]},
                )
            ]
        )
    )
    monkeypatch.chdir(tmp_path)
    ingestion.create(
        [SourceConfig(name=name, type="jira", base_url_or_path=base_url)],
        use_cache=False,
        connector_factory=lambda _: SimpleNamespace(
            reader=fake.reader, converter=converter
        ),
        collections_path=str(isolated_home / ".indexed" / "data" / "collections"),
    )
    _define(tmp_path, name)
    (isolated_home / ".indexed" / "config.toml").write_text(
        "[core.v1.search]\ninclude_full_text = true\ninclude_all_chunks = true\n"
    )
    query = f"{issue} {description}"
    cli = json.loads(
        _installed_cli(tmp_path, "search", query, "--json", "--min-relevance", "0")
    )
    hit = next(hit for hit in cli["documents"][0]["hits"] if hit["chunk"] == 1)
    assert hit["text"] == description
    assert hit["locator"] == {"kind": "headings", "headings": ["Inbound pallets"]}
    expanded = json.loads(_installed_cli(tmp_path, "expand", hit["ref"], "--json"))
    anchor = next(chunk for chunk in expanded["chunks"] if chunk["role"] == "match")
    assert (anchor["chunk"], anchor["text"], anchor["locator"]) == (
        1,
        description,
        hit["locator"],
    )
    assert JIRA_DESCRIPTION_MARKER not in json.dumps([cli, expanded])

    async def verify_mcp() -> None:
        async with _mcp_session(tmp_path) as session:
            answer = await _tool(session, "search", query=query, min_relevance=0.0)
            assert _normalized(answer) == _normalized(cli)
            assert await _tool(session, "expand", reference=hit["ref"]) == expanded

    asyncio.run(verify_mcp())
