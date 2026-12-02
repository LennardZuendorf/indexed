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
import os
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.config import reload as reload_config
from indexed.core.v1.config_models import CoreV1SearchConfig
from tests.conftest import model_available

runner = CliRunner()

pytestmark = [
    pytest.mark.skipif(
        not model_available(),
        reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
    ),
]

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
def v2_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A v2 files collection in an isolated global store, at default config.

    Mirrors ``test_mcp_storage_parity.isolated_home``: ``Path.home`` is patched
    so ``~/.indexed`` is per-test, while ``HF_HOME``/
    ``SENTENCE_TRANSFORMERS_HOME`` keep pointing at the real model cache (a
    cache miss would become a network call, and offline mode forbids one).
    """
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
    monkeypatch.setenv("TQDM_DISABLE", "1")
    monkeypatch.setattr(Path, "home", lambda: home)
    reload_config()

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

    manifest_path = home / ".indexed" / "data" / "collections" / COLLECTION
    manifest = json.loads((manifest_path / "manifest.json").read_text())
    # The subject of this net: a v2 collection, not a v1 one that happens to
    # carry the right defaults.
    assert manifest["version"] == "2"
    assert manifest["engine"]["scoreKind"] == "cosine"

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "indexed.toml").write_text(
        f'version = 1\n\n[collections]\nuse = ["{COLLECTION}"]\n', encoding="utf-8"
    )
    monkeypatch.chdir(repo)
    try:
        yield repo
    finally:
        reload_config()


def _cli_search(query: str, *extra: str) -> dict:
    result = runner.invoke(
        app, ["--log-level", "ERROR", "search", query, "--json", *extra]
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _roots_callback(repo: Path):
    from mcp.types import FileUrl, ListRootsResult, Root

    async def callback(_context):
        return ListRootsResult(
            roots=[Root(uri=FileUrl(repo.resolve().as_uri()), name=repo.name)]
        )

    return callback


def _extract_payload(result) -> dict:
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured.get("result", structured)
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            return json.loads(text)
    raise AssertionError(f"no parseable payload in MCP result: {result!r}")


async def _drive_mcp(repo: Path, query: str) -> dict:
    """One live stdio server, scoped by the client's roots (never its cwd)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "indexed.mcp.cli", "run", "--no-banner"],
        cwd=str(repo),
        env={**os.environ},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(
            read,
            write,
            list_roots_callback=_roots_callback(repo),
            read_timeout_seconds=timedelta(seconds=180),
        ) as session:
            await session.initialize()
            return _extract_payload(await session.call_tool("search", {"query": query}))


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
