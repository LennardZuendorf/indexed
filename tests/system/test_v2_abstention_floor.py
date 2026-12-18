"""System test: the shipped abstention floor on a **v2** collection.

#397 made an unanswerable query abstain at the shipped defaults: a hit below
``[core.v1.search] min_relevance`` (unified relevance) is dropped, so an
empty answer is distinguishable from a weak one. The number shipped there is
the real-corpus measurement (``docs/spec/eval/abstention-floor-2026-12-02.md``);
the M2 harness applies its own frozen 0.60 floor explicitly, so the two are
allowed to differ. The nets that pin the product floor are either
fake engine results (``tests/unit/indexed/mcp/test_search_abstention.py``) or
the M2 harness (``src/indexed/eval/mixed_scope.py``); every *real* v2 net in the
suite runs with the floor switched off (the ``no_relevance_floor`` fixture).
Nothing therefore proved that a v2 collection, at default configuration,
actually abstains — and v2 is the engine the M2 golden set measures. This net
closes that gap on both surfaces over one real v2 collection in the global
store.
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.core.v1.config_models import CoreV1SearchConfig
from tests.conftest import model_available
from tests.system.test_mcp_v2_out_of_process import (
    EXACT_COLLECTION,
    EXACT_DOCUMENT,
    EXACT_QUERY,
    SECOND_COLLECTION,
    _define,
    _installed_cli,
    _mcp_session,
    _normalized,
    _require_cached_model,
    exact_query_vector as exact_query_vector,
    _search_config,
    _tool,
    exact_scope as exact_scope,
    isolated_home as isolated_home,
)

runner = CliRunner()

COLLECTION = "files-v2-floor"
#: The floor the product ships (measured on a real corpus, not the M2 harness's
#: frozen 0.60). Read from the config so this net asserts "the default abstains"
#: rather than re-pinning a literal in a second place.
SHIPPED_FLOOR = CoreV1SearchConfig().min_relevance
# Deliberately unrelated to the corpus: nothing here should answer a question
# about refunds, so the only correct answer is "no evidence".
UNANSWERABLE = "what is the refund policy for annual enterprise plans"
ANSWERED = "vector indexing embeddings retrieval"


@pytest.fixture
def v2_scope(
    tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """A real v2 files collection in the isolated global store, at default config."""
    if not model_available():
        pytest.skip("Embedding model not cached (requires all-MiniLM-L6-v2)")
    monkeypatch.chdir(tmp_path)

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "alpha.txt").write_text(
        "Semantic search finds documents by meaning rather than exact keywords.\n"
    )
    (corpus / "beta.txt").write_text(
        "Vector indexing and embeddings power modern document retrieval systems.\n"
    )

    # Create from a directory without a definition: a definition may only select
    # collections that already exist in the store.
    created = runner.invoke(
        app,
        [
            "--log-level",
            "ERROR",
            "--engine",
            "v2",
            "create",
            "files",
            "--collection",
            COLLECTION,
            "--path",
            str(corpus),
            "--no-cache",
        ],
    )
    assert created.exit_code == 0, created.stdout + created.stderr

    manifest_path = isolated_home / ".indexed" / "data" / "collections" / COLLECTION
    manifest = json.loads((manifest_path / "manifest.json").read_text())
    # The subject of this net: a v2 collection, not a v1 one that happens to
    # carry the right defaults.
    assert manifest["version"] == "2"
    assert manifest["engine"]["scoreKind"] == "cosine"

    repo = tmp_path / "repo"
    repo.mkdir()
    _define(repo, COLLECTION)
    monkeypatch.chdir(repo)
    return repo


def _cli_search(query: str, *extra: str) -> dict:
    return json.loads(_installed_cli(Path.cwd(), "search", query, "--json", *extra))


async def _drive_mcp(repo: Path, query: str) -> dict:
    async with _mcp_session(repo) as session:
        return await _tool(session, "search", query=query)


def test_v2_default_config_abstains_on_an_unanswerable_query(v2_scope: Path) -> None:
    payload = _cli_search(UNANSWERABLE)

    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["documents"] == []
    assert payload["abstained"] is True
    assert payload["min_relevance"] == SHIPPED_FLOOR
    # A searchable source answered with nothing, which is not a failure.
    assert [source["status"] for source in payload["sources"]] == ["ok"]
    assert payload["collection_errors"] == []


def test_v2_zero_floor_restores_unfiltered_results(v2_scope: Path) -> None:
    payload = _cli_search(UNANSWERABLE, "--min-relevance", "0")

    assert payload["counts"]["hits"] > 0
    assert payload["documents"]
    # The pre-#397 answer: no floor was applied, so nothing claims one.
    assert "min_relevance" not in payload
    assert "abstained" not in payload


def test_v2_answered_query_still_answers(v2_scope: Path) -> None:
    payload = _cli_search(ANSWERED)

    assert payload["documents"], "the answered query must keep its evidence"
    assert payload["abstained"] is False
    assert payload["min_relevance"] == SHIPPED_FLOOR


def test_mcp_search_on_the_same_v2_scope_abstains(v2_scope: Path) -> None:
    payload = asyncio.run(_drive_mcp(v2_scope, UNANSWERABLE))

    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["documents"] == []
    assert payload["abstained"] is True
    assert payload["min_relevance"] == SHIPPED_FLOOR
    # The floor's cost is stated on the MCP surface too: the same three keys the
    # CLI emits, so a client can tell a refusal from an absence.
    assert payload["suppressed_hits"] > 0
    assert payload["top_suppressed_relevance"] < SHIPPED_FLOOR


def test_installed_rerank_uses_whole_scope_guard(exact_scope: Path) -> None:
    _require_cached_model("cross-encoder/ms-marco-MiniLM-L-6-v2")

    _define(exact_scope, EXACT_COLLECTION, SECOND_COLLECTION)
    _search_config()
    disabled = _cli_search(EXACT_QUERY)
    assert disabled["collection_errors"] == []
    assert disabled["min_relevance"] == SHIPPED_FLOOR

    protected = _cli_search(EXACT_QUERY, "--rerank")
    message = "Cross-encoder reranking was skipped to retain a defining exact match."
    assert protected["collection_errors"] == [
        {"collection": collection, "error": message}
        for collection in sorted((EXACT_COLLECTION, SECOND_COLLECTION))
    ]
    assert {source["status"] for source in protected["sources"]} == {"ok"}
    assert set(protected["collections"]) == {EXACT_COLLECTION, SECOND_COLLECTION}
    assert {doc["score_kind"] for doc in protected["documents"]} == {"hybrid"}
    assert _normalized({**protected, "collection_errors": []}) == _normalized(disabled)
    rendered = _installed_cli(exact_scope, "search", EXACT_QUERY, "--rerank")
    assert message in rendered
    assert EXACT_COLLECTION in rendered and SECOND_COLLECTION in rendered

    _search_config(rerank=True)
    raised = 0.92
    reranked = _cli_search(EXACT_QUERY, "--min-relevance", str(raised), "--rerank")
    assert reranked["collection_errors"] == []
    assert reranked["min_relevance"] == raised
    assert reranked["documents"]
    assert {doc["score_kind"] for doc in reranked["documents"]} == {"rerank"}
    assert max(hit["score"] for doc in reranked["documents"] for hit in doc["hits"]) > 1
    assert set(reranked["collections"]) == {EXACT_COLLECTION, SECOND_COLLECTION}
    assert _normalized(_cli_search(EXACT_QUERY, "--no-rerank")) == _normalized(disabled)

    async def verify_mcp() -> None:
        async with _mcp_session(exact_scope) as session:
            mcp_protected = await _tool(session, "search", query=EXACT_QUERY)
            assert _normalized(mcp_protected) == _normalized(protected)
            mcp_reranked = await _tool(
                session, "search", query=EXACT_QUERY, min_relevance=raised
            )
            assert _normalized(mcp_reranked) == _normalized(reranked)

    asyncio.run(verify_mcp())


def test_dense_control_keeps_raw_scores_and_public_floor(exact_scope: Path) -> None:
    from indexed.core.engine import search

    _search_config(caps=8, ranking="dense")
    base = Path.home() / ".indexed" / "data" / "collections"

    def dense_results(score_threshold: float | None = None) -> list:
        return search(
            EXACT_QUERY,
            collections_path=str(base),
            ranking="dense",
            rerank=False,
            max_docs=8,
            max_chunks=8,
            score_threshold=score_threshold,
            include_matched_chunks=True,
        )[EXACT_COLLECTION]["results"]

    release = dense_results()
    cli = _cli_search(EXACT_QUERY, "--min-relevance", "0")
    assert all(doc["score_kind"] == "cosine" for doc in cli["documents"])
    cli_hits = {
        (doc["id"], hit["chunk"]): hit["score"]
        for doc in cli["documents"]
        for hit in doc["hits"]
    }
    raw_hits = {
        (doc["id"], hit["chunkNumber"]): hit["score"]
        for doc in release
        for hit in doc["matchedChunks"]
    }
    assert cli_hits == {key: round(score, 4) for key, score in raw_hits.items()}
    assert [doc["id"] for doc in cli["documents"]] == [doc["id"] for doc in release]
    definition_score = raw_hits[EXACT_DOCUMENT, 1]
    assert definition_score == pytest.approx(0.732)

    def cli_at(floor: float, limit: int) -> dict:
        return _cli_search(
            EXACT_QUERY, "--min-relevance", str(floor), "--limit", str(limit)
        )

    below = math.nextafter(definition_score, 0)
    above = math.nextafter(definition_score, 1)
    for threshold in (below, definition_score, above):
        exact_result = next(
            doc for doc in dense_results(threshold) if doc["id"] == EXACT_DOCUMENT
        )
        assert [hit["chunkNumber"] for hit in exact_result["matchedChunks"]] == (
            [0] if threshold == above else [0, 1]
        )

    floor_payloads = {
        floor: cli_at(floor, 8) for floor in (below, definition_score, above)
    }
    for floor, answer in floor_payloads.items():
        expected_chunks = [0] if floor == above else [1, 0]
        assert [
            hit["chunk"] for hit in answer["documents"][0]["hits"]
        ] == expected_chunks
    for limit in (1, 2):
        assert [
            hit["chunk"]
            for hit in cli_at(definition_score, limit)["documents"][0]["hits"]
        ] == [1, 0]

    async def verify_mcp() -> None:
        async with _mcp_session(exact_scope) as session:
            unfiltered = await _tool(
                session, "search", query=EXACT_QUERY, min_relevance=0
            )
            assert _normalized(unfiltered) == _normalized(cli)
            for floor in (below, definition_score, above):
                answer = await _tool(
                    session, "search", query=EXACT_QUERY, min_relevance=floor
                )
                assert _normalized(answer) == _normalized(floor_payloads[floor])

    asyncio.run(verify_mcp())

    # A discoverable, valid manifest whose vector store cannot be read.
    failed = "broken"
    shutil.copytree(base / SECOND_COLLECTION, base / failed)
    (base / failed / "storage" / "default__vector_store.json").write_text("{")
    _define(exact_scope, EXACT_COLLECTION, failed)
    partial = _cli_search(EXACT_QUERY)
    assert partial["collections"] == [EXACT_COLLECTION]
    assert {
        source["collection"]: source["status"] for source in partial["sources"]
    } == {
        EXACT_COLLECTION: "ok",
        failed: "failed",
    }
    assert [entry["collection"] for entry in partial["collection_errors"]] == [failed]
    assert _normalized(
        asyncio.run(_drive_mcp(exact_scope, EXACT_QUERY))
    ) == _normalized(partial)
