"""v2 SEARCH path tests (core-v2/2c ``retrieval.search``).

Result-shape, threshold, discovery, per-collection error handling and the
Settings-untouched proof are MODEL-FREE (MockEmbedding). The KNOWN-HIT relevance
test gates on ``model_available()`` and uses the real corpus + model.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from indexed.core.v2 import ingestion, retrieval
from indexed.core.v2.config_models import CoreV2RerankConfig
from indexed.protocols import SourceConfig

from tests.conftest import model_available

from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    mock_embedding,
)

pytestmark = pytest.mark.unit


def _cross_encoder_cached() -> bool:
    """True when the default cross-encoder rerank model is already cached.

    Mirrors ``model_available()`` for the embedding model — enabling rerank the
    first time downloads the CE model (opt-in), so real-CE tests gate on this.
    """
    from indexed.core.v2.embedding.local import _is_model_cached

    return _is_model_cached("cross-encoder/ms-marco-MiniLM-L-6-v2")


def _cfg(name: str) -> SourceConfig:
    return SourceConfig(name=name, type="localFiles", base_url_or_path="")


def _build(cols: Path, name: str, docs) -> None:
    with mock_embedding(embed_dim=8):
        ingestion.create(
            [SourceConfig(name=name, type="localFiles", base_url_or_path="/corpus")],
            use_cache=False,
            connector_factory=make_connector_factory(docs),
            collections_path=str(cols),
        )


def test_search_returns_v1_result_shape(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    docs = [make_doc("d1", ["penguin migration", "second chunk"])]
    _build(cols, "c1", docs)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            include_matched_chunks=True,
        )

    assert set(res.keys()) == {"c1"}
    per = res["c1"]
    assert per["collectionName"] == "c1"
    assert "indexerName" in per
    assert "error" not in per
    doc = per["results"][0]
    assert doc["id"] == "d1"
    assert "url" in doc and "path" in doc
    chunk = doc["matchedChunks"][0]
    assert set(chunk) == {"chunkNumber", "score", "content"}
    assert isinstance(chunk["score"], float)
    # Content mirrors v1's `{indexedData, metadata}` so a hit can say WHERE it
    # sits (issue #108/#109); metadata is the docstore node's own dict.
    assert chunk["content"]["indexedData"] == "penguin migration"
    assert isinstance(chunk["content"]["metadata"], dict)
    # The collection's reader type rides along with the results, for the same
    # reason: it is the only true per-hit source discriminator.
    assert per["sourceType"] == "localFiles"


def test_search_omits_content_when_not_requested(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin"])])
    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin", configs=[_cfg("c1")], collections_path=str(cols)
        )
    chunk = res["c1"]["results"][0]["matchedChunks"][0]
    assert "content" not in chunk


def test_full_text_and_all_chunks_absent_by_default(tmp_path: Path) -> None:
    """R4 parity: neither field appears unless explicitly requested (v1)."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin migration", "second chunk"])])
    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin", configs=[_cfg("c1")], collections_path=str(cols)
        )
    doc = res["c1"]["results"][0]
    assert "text" not in doc
    assert "allChunks" not in doc


def test_include_full_text_attaches_reconstructed_text(tmp_path: Path) -> None:
    """``include_full_text`` reconstructs the document text from its chunk nodes
    (v2 keeps no ``documents/<id>.json``)."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin migration", "second chunk"])])
    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            include_full_text=True,
        )
    doc = res["c1"]["results"][0]
    assert doc["id"] == "d1"
    assert "penguin migration" in doc["text"]
    assert "second chunk" in doc["text"]


def test_include_all_chunks_returns_every_document_chunk(tmp_path: Path) -> None:
    """``include_all_chunks`` returns ALL of a matched doc's chunks (not only the
    matched ones), in order, in v1's ``{"indexedData": ...}`` shape."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin migration", "second chunk"])])
    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            include_all_chunks=True,
        )
    doc = res["c1"]["results"][0]
    all_chunks = doc["allChunks"]
    assert [c["indexedData"] for c in all_chunks] == [
        "penguin migration",
        "second chunk",
    ]
    # No original per-chunk metadata → v1's minimal on-disk shape (indexedData only).
    assert all(set(c) == {"indexedData"} for c in all_chunks)


def test_all_chunks_recovers_original_chunk_metadata(tmp_path: Path) -> None:
    """A chunk that carried its own metadata surfaces it in ``allChunks`` with the
    engine-owned keys (source_id/url/chunk_number/collection/modified_time)
    stripped — v1's on-disk ``{"indexedData", "metadata"}`` shape."""
    cols = tmp_path / "cols"
    doc = {
        "id": "d1",
        "url": "u",
        "modifiedTime": "2026-01-10T00:00:00+00:00",
        "text": "body",
        "chunks": [{"indexedData": "penguin", "metadata": {"heading": "Intro"}}],
    }
    _build(cols, "c1", [doc])
    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            include_all_chunks=True,
        )
    (chunk,) = res["c1"]["results"][0]["allChunks"]
    assert chunk["indexedData"] == "penguin"
    assert chunk["metadata"] == {"heading": "Intro"}  # engine keys stripped


def test_search_never_resolves_settings_llm(tmp_path: Path) -> None:
    """Retriever-only: the search path must NEVER read ``Settings.llm`` (no
    as_query_engine, no OpenAI-by-default trap). We install a property that
    raises on any access and assert the search still succeeds."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin migration"])])

    from llama_index.core import Settings

    original = type(Settings).llm

    def _boom(self):  # noqa: ANN001, ANN202
        raise AssertionError("search resolved Settings.llm — must be retriever-only")

    type(Settings).llm = property(_boom)
    try:
        with mock_embedding(embed_dim=8):
            res = retrieval.search(
                "penguin", configs=[_cfg("c1")], collections_path=str(cols)
            )
    finally:
        type(Settings).llm = original

    assert res["c1"]["results"], "search should return hits without touching the LLM"


def test_score_threshold_filters_below_cutoff(tmp_path: Path) -> None:
    """v2 threshold keeps ``score >= threshold`` (cosine, higher-better).

    MockEmbedding yields identical vectors → cosine ≈ 1.0, so a 1.5 cutoff drops
    everything while a 0.5 cutoff keeps the hit."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin"])])

    with mock_embedding(embed_dim=8):
        keep = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            score_threshold=0.5,
            ranking="dense",
        )
        drop = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            score_threshold=1.5,
            ranking="dense",
        )

    assert keep["c1"]["results"]
    assert drop["c1"]["results"] == []


def test_zero_score_threshold_retains_negative_cosine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llama_index.core.embeddings import MockEmbedding

    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin"])])
    monkeypatch.setattr(
        MockEmbedding, "_get_query_embedding", lambda self, query: [-1.0] * 8
    )

    with mock_embedding(embed_dim=8):
        results = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            score_threshold=0.0,
            ranking="dense",
        )

    assert [doc["id"] for doc in results["c1"]["results"]] == ["d1"]


def test_search_discovers_all_v2_collections_when_configs_none(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin"])])
    _build(cols, "c2", [make_doc("d2", ["walrus"])])

    with mock_embedding(embed_dim=8):
        res = retrieval.search("anything", configs=None, collections_path=str(cols))

    assert set(res.keys()) == {"c1", "c2"}


def test_search_missing_collection_returns_error_entry_not_raise(
    tmp_path: Path,
) -> None:
    cols = tmp_path / "cols"
    cols.mkdir()
    with mock_embedding(embed_dim=8):
        res = retrieval.search("q", configs=[_cfg("ghost")], collections_path=str(cols))
    assert "error" in res["ghost"]


@pytest.mark.slow
@pytest.mark.skipif(
    not model_available(), reason="Embedding model not cached (all-MiniLM-L6-v2)"
)
def test_search_known_hit_with_real_model(tmp_path: Path, files_corpus: Path) -> None:
    """Real model + real files corpus: the needle doc is the top hit for its
    query, and a different query ranks a different doc first (not just 'no
    error')."""
    from indexed.connectors.files.connector import FileSystemConnector

    cols = tmp_path / "cols"
    ingestion.create(
        [
            SourceConfig(
                name="files-v2", type="localFiles", base_url_or_path=str(files_corpus)
            )
        ],
        use_cache=False,
        connector_factory=lambda cfg: FileSystemConnector(path=str(files_corpus)),
        collections_path=str(cols),
    )

    needle = retrieval.search(
        "penguin migration antarctic coastline",
        configs=[_cfg("files-v2")],
        collections_path=str(cols),
        include_matched_chunks=True,
    )
    ranked = [d["id"] for d in needle["files-v2"]["results"]]
    assert ranked, "expected at least one hit"
    assert ranked[0] == "needle.txt", ranked

    other = retrieval.search(
        "semantic search finds documents by meaning",
        configs=[_cfg("files-v2")],
        collections_path=str(cols),
    )
    other_ranked = [d["id"] for d in other["files-v2"]["results"]]
    assert other_ranked[0] != "needle.txt", other_ranked
    # v2 score is cosine, higher-is-better (0..1).
    top_score = needle["files-v2"]["results"][0]["matchedChunks"][0]["score"]
    assert 0.0 < top_score <= 1.0


# --- R10: optional reranking -------------------------------------------------


def test_rerank_disabled_imports_no_cross_encoder(tmp_path: Path) -> None:
    """Disabled (the default) → zero cost: the search must import NO
    ``sentence_transformers`` / ``CrossEncoder`` at all.

    An import guard fails the search if any ``sentence_transformers`` import is
    attempted during a rerank-disabled search (MockEmbedding, so nothing else
    would legitimately import it)."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin migration"]), make_doc("d2", ["x"])])

    import builtins

    real_import = builtins.__import__

    def _guard(name, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if name == "sentence_transformers" or name.startswith("sentence_transformers."):
            raise AssertionError(f"rerank disabled must not import {name!r}")
        return real_import(name, *args, **kwargs)

    with mock_embedding(embed_dim=8):
        with patch("builtins.__import__", side_effect=_guard):
            res = retrieval.search(
                "penguin", configs=[_cfg("c1")], collections_path=str(cols)
            )
    assert res["c1"]["results"], "disabled-rerank search still returns hits"


def test_rerank_enabled_reorders_and_respects_top_n(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enabled → the postprocessor is constructed with the configured model +
    ``top_n``, and its reordered/truncated node list drives the output (order
    changes, ``top_n`` respected). Deterministic via a FAKE reranker (no CE
    download), so this runs everywhere; the real-CE path is a gated test below.
    """
    cols = tmp_path / "cols"
    _build(
        cols,
        "c1",
        [
            make_doc("d1", ["alpha"]),
            make_doc("d2", ["beta"]),
            make_doc("d3", ["gamma"]),
        ],
    )

    with mock_embedding(embed_dim=8):
        baseline = retrieval.search(
            "alpha", configs=[_cfg("c1")], collections_path=str(cols)
        )
    baseline_ids = [d["id"] for d in baseline["c1"]["results"]]
    assert len(baseline_ids) == 3

    monkeypatch.setattr(
        "indexed.core.v2.retrieval.resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=True, model="test-ce", top_n=2),
    )

    import llama_index.core.postprocessor as pp

    class _FakeRerank:
        seen: dict = {}

        def __init__(self, *, model: str, top_n: int, trust_remote_code: bool) -> None:
            assert not trust_remote_code
            _FakeRerank.seen = {"model": model, "top_n": top_n}
            self._top_n = top_n

        def postprocess_nodes(self, nodes, *, query_str=None, query_bundle=None):  # noqa: ANN001, ANN002, ANN003, ANN202
            # Give later base candidates higher neural scores.
            for rank, node in enumerate(nodes):
                node.score = float(rank)
            return list(reversed(nodes))[: self._top_n]

    monkeypatch.setattr(pp, "SentenceTransformerRerank", _FakeRerank)

    with mock_embedding(embed_dim=8):
        reranked = retrieval.search(
            "alpha", configs=[_cfg("c1")], collections_path=str(cols)
        )
    reranked_ids = [d["id"] for d in reranked["c1"]["results"]]

    assert _FakeRerank.seen == {"model": "test-ce", "top_n": 2}
    assert len(reranked_ids) == 2  # top_n respected
    assert reranked_ids == list(reversed(baseline_ids))[:2]  # order changed


@pytest.mark.unit
def test_reranked_response_uses_rerank_score_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enabled rerank REPLACES ``NodeWithScore.score`` with a cross-encoder
    relevance, so the response must report ``scoreKind == "rerank"`` — not the
    manifest's ``"cosine"`` — or downstream mixed-engine sorting mislabels the
    scores (PR #158 review #8). ``_apply_rerank`` is stubbed to identity so no
    real cross-encoder loads."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin migration"])])

    monkeypatch.setattr(
        retrieval,
        "resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=True, model="x", top_n=3),
    )
    monkeypatch.setattr(retrieval, "_apply_rerank", lambda nws, q, cfg: nws)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin", configs=[_cfg("c1")], collections_path=str(cols)
        )

    assert res["c1"]["scoreKind"] == "rerank"


@pytest.mark.slow
@pytest.mark.skipif(
    not (model_available() and _cross_encoder_cached()),
    reason="embedding or cross-encoder model not cached",
)
def test_rerank_enabled_real_cross_encoder(
    tmp_path: Path, files_corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real cross-encoder over the real corpus: rerank runs end to end and
    honours ``top_n`` (opt-in; gated on the CE model being cached)."""
    from indexed.connectors.files.connector import FileSystemConnector

    cols = tmp_path / "cols"
    ingestion.create(
        [
            SourceConfig(
                name="files-v2", type="localFiles", base_url_or_path=str(files_corpus)
            )
        ],
        use_cache=False,
        connector_factory=lambda cfg: FileSystemConnector(path=str(files_corpus)),
        collections_path=str(cols),
    )

    monkeypatch.setattr(
        "indexed.core.v2.retrieval.resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=True, top_n=2),
    )
    res = retrieval.search(
        "penguin migration antarctic coastline",
        configs=[_cfg("files-v2")],
        collections_path=str(cols),
        include_matched_chunks=True,
    )
    docs = res["files-v2"]["results"]
    assert docs, "reranked search returns hits"
    assert len(docs) <= 2  # top_n respected


# --- core-v2-discoverability/2: per-call `rerank` override -------------------


def test_rerank_true_overrides_disabled_config_without_mutating_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rerank=True`` forces a rerank even when ``[core.v2.rerank]`` is
    disabled, and never mutates the resolved config object (CLI --rerank on
    one call must not leak into config.toml or later calls)."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["alpha"]), make_doc("d2", ["beta"])])

    disabled_cfg = CoreV2RerankConfig(enabled=False, model="test-ce", top_n=1)
    monkeypatch.setattr(retrieval, "resolve_rerank_config", lambda: disabled_cfg)

    applied_cfgs = []
    monkeypatch.setattr(
        retrieval,
        "_apply_rerank",
        lambda nws, q, cfg: applied_cfgs.append(cfg) or nws,
    )

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "alpha",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            rerank=True,
        )

    assert len(applied_cfgs) == 1, "rerank=True must apply rerank despite enabled=False"
    assert applied_cfgs[0].enabled is True
    assert disabled_cfg.enabled is False  # the resolved config is untouched
    assert res["c1"]["scoreKind"] == "rerank"


def test_rerank_false_overrides_enabled_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rerank=False`` suppresses rerank even when ``[core.v2.rerank]`` is
    enabled."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["alpha"])])

    monkeypatch.setattr(
        retrieval,
        "resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=True, model="test-ce", top_n=1),
    )

    def _must_not_run(nws, q, cfg):  # noqa: ANN001, ANN202
        raise AssertionError("rerank=False must not apply rerank")

    monkeypatch.setattr(retrieval, "_apply_rerank", _must_not_run)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "alpha",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            rerank=False,
        )

    assert res["c1"]["scoreKind"] != "rerank"


def test_rerank_never_writes_to_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """issue #186: enabling rerank must never write to stdout — it corrupts
    --simple-output JSON parsing even with stderr separately redirected."""
    import io

    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["penguin migration"])])

    monkeypatch.setattr(
        retrieval,
        "resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=True, model="x", top_n=3),
    )

    class _NoisyRerank:
        def __init__(self, *, model: str, top_n: int, trust_remote_code: bool) -> None:
            assert not trust_remote_code
            print("a third-party library writes a warning directly to stdout")
            self._top_n = top_n

        def postprocess_nodes(self, nodes, *, query_str=None, query_bundle=None):
            return nodes[: self._top_n]

    import llama_index.core.postprocessor as pp

    monkeypatch.setattr(pp, "SentenceTransformerRerank", _NoisyRerank)

    captured = io.StringIO()
    import contextlib

    with mock_embedding(embed_dim=8):
        with contextlib.redirect_stdout(captured):
            retrieval.search(
                "penguin", configs=[_cfg("c1")], collections_path=str(cols)
            )

    assert captured.getvalue() == ""


def test_rerank_none_defers_to_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rerank=None`` (the default — no override requested) leaves the
    resolved config in charge, unchanged from before this override existed."""
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc("d1", ["alpha"])])

    monkeypatch.setattr(
        retrieval,
        "resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=True, model="test-ce", top_n=1),
    )
    monkeypatch.setattr(retrieval, "_apply_rerank", lambda nws, q, cfg: nws)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "alpha", configs=[_cfg("c1")], collections_path=str(cols)
        )

    assert res["c1"]["scoreKind"] == "rerank"


# ── query-time git awareness (#60/#144/#146) ───────────────────────────────


def _build_files_at(cols: Path, name: str, docs, base_path: Path) -> None:
    """Build a v2 collection whose manifest ``basePath`` is ``base_path``."""
    with mock_embedding(embed_dim=8):
        ingestion.create(
            [
                SourceConfig(
                    name=name, type="localFiles", base_url_or_path=str(base_path)
                )
            ],
            use_cache=False,
            connector_factory=make_connector_factory(
                docs, {"type": "localFiles", "basePath": str(base_path)}
            ),
            collections_path=str(cols),
        )


def _commit(repo: Path, *args: str) -> None:
    from tests.conftest import run_git

    run_git(repo, *args)


def _mtime(path: Path) -> str:
    """The ISO value the files reader records on the node when indexing ``path``."""
    from indexed.connectors.files.files_document_reader import FilesDocumentReader

    return FilesDocumentReader._read_file_modification_time(str(path)).isoformat()


def test_changed_since_keeps_only_changed_documents(
    tmp_path: Path, git_repo: Path
) -> None:
    (git_repo / "changed.txt").write_text("penguin one")
    (git_repo / "stale.txt").write_text("walrus one")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "files")
    (git_repo / "changed.txt").write_text("penguin two")
    _commit(git_repo, "commit", "-am", "edit penguin")

    cols = tmp_path / "cols"
    docs = [
        make_doc("changed.txt", ["penguin migration"]),
        make_doc("stale.txt", ["walrus migration"]),
    ]
    _build_files_at(cols, "c1", docs, git_repo)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            changed_since="HEAD~1",
        )

    assert [d["id"] for d in res["c1"]["results"]] == ["changed.txt"]
    # An applied filter is reported too, so callers can tell it apart from a skip.
    assert res["c1"]["gitFilter"] == {"ref": "HEAD~1", "applied": True}


def test_changed_since_filters_before_grouping_so_max_docs_still_fills(
    tmp_path: Path, git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The filter runs on NODES, before grouping: a stale doc must not occupy a
    ``max_docs`` slot and leave the result set short."""
    for name in ("a.txt", "b.txt", "stale.txt"):
        (git_repo / name).write_text("one")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "files")
    for name in ("a.txt", "b.txt"):
        (git_repo / name).write_text("two")
    _commit(git_repo, "commit", "-am", "edit two")

    cols = tmp_path / "cols"
    docs = [
        make_doc("stale.txt", ["penguin stale"]),  # first indexed on purpose
        make_doc("a.txt", ["penguin a"]),
        make_doc("b.txt", ["penguin b"]),
    ]
    _build_files_at(cols, "c1", docs, git_repo)

    seen: dict[str, set[str]] = {}
    original = retrieval._group_by_document

    def spy(nodes, **kwargs):  # noqa: ANN001, ANN003, ANN202
        seen["sources"] = {n.node.metadata["source_id"] for n in nodes}
        return original(nodes, **kwargs)

    monkeypatch.setattr(retrieval, "_group_by_document", spy)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            max_docs=2,
            changed_since="HEAD~1",
        )

    assert seen["sources"] == {"a.txt", "b.txt"}
    assert len(res["c1"]["results"]) == 2


@pytest.mark.parametrize("cross_encoder", [False, True])
def test_changed_since_filters_before_cross_encoder_top_n(
    tmp_path: Path, git_repo: Path, monkeypatch: pytest.MonkeyPatch, cross_encoder: bool
) -> None:
    for name in ("unchanged.txt", "changed.txt"):
        (git_repo / name).write_text("initial")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "baseline")
    (git_repo / "changed.txt").write_text("updated")
    cols = tmp_path / "cols"
    _build_files_at(
        cols,
        "c1",
        [make_doc("unchanged.txt", ["penguin"]), make_doc("changed.txt", ["penguin"])],
        git_repo,
    )
    seen: list[list[str]] = []

    def fake_rerank(nodes, query, cfg):  # noqa: ANN001, ANN202
        ordered = sorted(
            nodes, key=lambda n: n.node.metadata["source_id"] != "unchanged.txt"
        )
        seen.append([n.node.metadata["source_id"] for n in ordered])
        return [n.model_copy(update={"score": 0.42}) for n in ordered[: cfg.top_n]]

    monkeypatch.setattr(
        retrieval,
        "resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=cross_encoder, model="x", top_n=1),
    )
    monkeypatch.setattr(retrieval, "_apply_rerank", fake_rerank)
    with mock_embedding(embed_dim=8):
        out = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            changed_since="HEAD",
        )["c1"]
    assert [doc["id"] for doc in out["results"]] == ["changed.txt"]
    assert out["gitFilter"] == {"ref": "HEAD", "applied": True}
    if cross_encoder:
        assert seen == [["changed.txt"]]
        assert out["scoreKind"] == "rerank"
        assert out["results"][0]["matchedChunks"][0]["score"] == pytest.approx(0.42)


def test_git_provenance_attaches_last_commit(tmp_path: Path, git_repo: Path) -> None:
    tracked = git_repo / "tracked.txt"
    tracked.write_text("penguin")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "add penguin")

    cols = tmp_path / "cols"
    _build_files_at(
        cols,
        "c1",
        [make_doc("tracked.txt", ["penguin"], modified_time=_mtime(tracked))],
        git_repo,
    )

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_provenance=True,
        )

    git = res["c1"]["results"][0]["git"]
    assert git["author"] == "Test"
    assert git["subject"] == "add penguin"
    assert git["commit"].startswith(git["short"])
    assert git["committedAt"].startswith("20")


@pytest.mark.parametrize("query_tz", ["UTC", "America/New_York"])
def test_git_provenance_survives_a_query_zone_switch(
    tmp_path: Path, git_repo: Path, query_tz: str
) -> None:
    """#279 B1: provenance must not depend on the QUERY process's timezone.

    The node timestamp is recorded while this process is in Europe/Stockholm and
    read back while it is in ``query_tz``. The untouched file keeps its ``git``
    block; a ``touch`` afterwards drops it under the same zone.
    """
    import contextlib
    import os
    import time

    @contextlib.contextmanager
    def _zone(zone: str):
        previous = os.environ.get("TZ")
        os.environ["TZ"] = zone
        time.tzset()
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous
            time.tzset()

    tracked = git_repo / "tracked.txt"
    tracked.write_text("penguin")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "add penguin")

    with _zone("Europe/Stockholm"):
        recorded = _mtime(tracked)

    cols = tmp_path / "cols"
    _build_files_at(
        cols,
        "c1",
        [make_doc("tracked.txt", ["penguin"], modified_time=recorded)],
        git_repo,
    )

    with _zone(query_tz), mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_provenance=True,
        )
    assert res["c1"]["results"][0]["git"]["subject"] == "add penguin"

    tracked.touch()
    with _zone(query_tz), mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_provenance=True,
        )
    assert "git" not in res["c1"]["results"][0]


def test_git_provenance_omits_a_stale_snapshot(tmp_path: Path, git_repo: Path) -> None:
    """The c2/c3 repro (#279 review, finding 2): index at c2, then commit c3
    without re-indexing. The row still shows c2's text, so it must NOT be
    credited to c3's commit."""
    tracked = git_repo / "tracked.txt"
    tracked.write_text("penguin c2")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "c2 penguin")

    cols = tmp_path / "cols"
    _build_files_at(
        cols,
        "c1",
        [make_doc("tracked.txt", ["penguin c2"], modified_time=_mtime(tracked))],
        git_repo,
    )

    tracked.write_text("penguin c3")
    _commit(git_repo, "commit", "-am", "c3 penguin")

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_provenance=True,
        )

    assert "git" not in res["c1"]["results"][0]


def test_git_options_attach_nothing_when_not_requested(
    tmp_path: Path, git_repo: Path
) -> None:
    (git_repo / "tracked.txt").write_text("penguin")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "add penguin")

    cols = tmp_path / "cols"
    _build_files_at(cols, "c1", [make_doc("tracked.txt", ["penguin"])], git_repo)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin", configs=[_cfg("c1")], collections_path=str(cols)
        )

    assert "git" not in res["c1"]["results"][0]
    assert "gitFilter" not in res["c1"]


def test_git_options_are_noops_for_a_non_files_reader(tmp_path: Path) -> None:
    cols = tmp_path / "cols"
    docs = [make_doc("JIRA-1", ["penguin"])]
    with mock_embedding(embed_dim=8):
        ingestion.create(
            [
                SourceConfig(
                    name="c1", type="jiraCloud", base_url_or_path="https://acme.test"
                )
            ],
            use_cache=False,
            connector_factory=make_connector_factory(
                docs, {"type": "jiraCloud", "baseUrl": "https://acme.test"}
            ),
            collections_path=str(cols),
        )
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            changed_since="HEAD",
            git_provenance=True,
            git_rerank=retrieval.GitRerankOptions(),
        )

    assert [d["id"] for d in res["c1"]["results"]] == ["JIRA-1"]
    assert "git" not in res["c1"]["results"][0]
    # The filter cannot apply to a non-files reader, and says so instead of
    # quietly returning unfiltered rows.
    assert res["c1"]["gitFilter"] == {
        "ref": "HEAD",
        "applied": False,
        "reason": "not-a-files-collection",
    }
    # Same visible skip for the re-rank (#144).
    assert res["c1"]["gitRerank"] == {
        "applied": False,
        "reason": "not-a-files-collection",
    }


def test_changed_since_invalid_ref_skips_the_filter(
    tmp_path: Path, git_repo: Path
) -> None:
    (git_repo / "a.txt").write_text("penguin")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "add a")

    cols = tmp_path / "cols"
    _build_files_at(cols, "c1", [make_doc("a.txt", ["penguin"])], git_repo)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            changed_since="no-such-ref",
        )

    assert [d["id"] for d in res["c1"]["results"]] == ["a.txt"]
    assert res["c1"]["gitFilter"] == {
        "ref": "no-such-ref",
        "applied": False,
        "reason": "unknown-ref",
    }


def test_git_options_are_noops_outside_a_repo(tmp_path: Path) -> None:
    """A files collection over a non-repo must not empty results or raise."""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.txt").write_text("penguin")

    cols = tmp_path / "cols"
    _build_files_at(cols, "c1", [make_doc("a.txt", ["penguin"])], corpus)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            changed_since="HEAD",
            git_provenance=True,
        )

    assert [d["id"] for d in res["c1"]["results"]] == ["a.txt"]
    assert "git" not in res["c1"]["results"][0]
    assert res["c1"]["gitFilter"] == {
        "ref": "HEAD",
        "applied": False,
        "reason": "no-git-repository",
    }


# ── line-level blame (#60) ─────────────────────────────────────────────────


def _spanned_doc(doc_id: str, chunks: list[tuple[str, int, int]]) -> dict:
    """A ConvertedDocument whose chunks carry the code chunker's line spans."""
    return {
        "id": doc_id,
        "url": f"u/{doc_id}",
        "modifiedTime": "2026-01-10T00:00:00+00:00",
        "text": " ".join(text for text, _s, _e in chunks),
        "chunks": [
            {"indexedData": text, "metadata": {"start_line": start, "end_line": end}}
            for text, start, end in chunks
        ],
    }


def _two_region_repo(repo: Path) -> tuple[str, str]:
    """code.py: c1 writes both regions, c2 rewrites the second one only."""
    (repo / "code.py").write_text("alpha penguin one\nbeta penguin two\n")
    _commit(repo, "add", ".")
    _commit(repo, "commit", "-m", "c1", "--date=2026-01-01T00:00:00+00:00")
    from tests.conftest import run_git

    first = run_git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / "code.py").write_text("alpha penguin one\nbeta penguin rewritten\n")
    _commit(
        repo,
        "commit",
        "-am",
        "c2",
        "--author=Second Author <second@test.com>",
        "--date=2026-01-02T00:00:00+00:00",
    )
    return first, run_git(repo, "rev-parse", "HEAD").stdout.strip()


def test_git_line_blame_attributes_each_chunk_to_its_own_commit(
    tmp_path: Path, git_repo: Path
) -> None:
    first, second = _two_region_repo(git_repo)

    cols = tmp_path / "cols"
    docs = [
        _spanned_doc(
            "code.py", [("alpha penguin one", 0, 0), ("beta penguin two", 1, 1)]
        )
    ]
    _build_files_at(cols, "c1", docs, git_repo)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_line_blame=True,
        )

    entry = res["c1"]["results"][0]
    # Line-level only: the document-level contract stays absent unless asked.
    assert "git" not in entry
    by_chunk = {chunk["chunkNumber"]: chunk for chunk in entry["matchedChunks"]}
    assert by_chunk[0]["git"]["commit"] == first
    assert (by_chunk[0]["git"]["startLine"], by_chunk[0]["git"]["endLine"]) == (1, 1)
    assert by_chunk[1]["git"]["commit"] == second
    assert by_chunk[1]["git"]["author"] == "Second Author"
    assert (by_chunk[1]["git"]["startLine"], by_chunk[1]["git"]["endLine"]) == (2, 2)


def test_git_line_blame_marks_uncommitted_lines(tmp_path: Path, git_repo: Path) -> None:
    _two_region_repo(git_repo)
    # An uncommitted edit to the second line, still on disk at query time.
    (git_repo / "code.py").write_text("alpha penguin one\nbeta penguin local only\n")

    cols = tmp_path / "cols"
    docs = [
        _spanned_doc(
            "code.py", [("alpha penguin one", 0, 0), ("beta penguin two", 1, 1)]
        )
    ]
    _build_files_at(cols, "c1", docs, git_repo)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_line_blame=True,
        )

    by_chunk = {
        chunk["chunkNumber"]: chunk
        for chunk in res["c1"]["results"][0]["matchedChunks"]
    }
    assert "git" in by_chunk[0]
    # The edited chunk's last touch is the working tree — named, not dressed up
    # as the committed ancestor it replaced.
    assert by_chunk[1]["git"]["uncommitted"] is True


def test_git_line_blame_omits_the_field_for_chunks_without_a_line_span(
    tmp_path: Path, git_repo: Path
) -> None:
    (git_repo / "plain.txt").write_text("penguin")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "add penguin")

    cols = tmp_path / "cols"
    _build_files_at(cols, "c1", [make_doc("plain.txt", ["penguin"])], git_repo)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_line_blame=True,
        )

    chunk = res["c1"]["results"][0]["matchedChunks"][0]
    # No span, no answer: a chunk without one never borrows the file-level commit.
    assert "git" not in chunk


def test_git_line_blame_costs_one_blame_call_per_admitted_document(
    tmp_path: Path, git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound is admitted documents (≤ max_docs), never nodes × chunks."""
    _two_region_repo(git_repo)  # code.py, two lines, two commits
    for name in ("alpha.py", "beta.py"):
        (git_repo / name).write_text(f"{name} walrus one\n{name} walrus two\n")
    _commit(git_repo, "add", ".")
    _commit(git_repo, "commit", "-m", "two more files")

    cols = tmp_path / "cols"
    docs = [
        _spanned_doc(
            "alpha.py", [("alpha walrus one", 0, 0), ("alpha walrus two", 1, 1)]
        ),
        _spanned_doc("beta.py", [("beta walrus one", 0, 0), ("beta walrus two", 1, 1)]),
    ]
    _build_files_at(cols, "c1", docs, git_repo)

    calls: list[str] = []
    original = retrieval.git_meta.blame_lines

    def counting(repo: str, path: str):
        calls.append(path)
        return original(repo, path)

    monkeypatch.setattr(retrieval.git_meta, "blame_lines", counting)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "walrus",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            max_docs=1,
            git_line_blame=True,
        )

    assert len(res["c1"]["results"]) == 1
    # One document admitted (two matched chunks of it) → exactly one blame.
    assert len(calls) == 1
    assert calls[0] in {"alpha.py", "beta.py"}


def test_git_line_blame_omits_the_field_outside_a_repo(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "code.py").write_text("penguin\n")

    cols = tmp_path / "cols"
    docs = [_spanned_doc("code.py", [("alpha penguin one", 0, 0)])]
    _build_files_at(cols, "c1", docs, corpus)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_line_blame=True,
        )

    assert [d["id"] for d in res["c1"]["results"]] == ["code.py"]
    assert "git" not in res["c1"]["results"][0]["matchedChunks"][0]


# ── git-signal re-rank (#144) ──────────────────────────────────────────────


def _scored_node(source_id: str, score: float):
    """One retrieved node with the metadata the re-rank reads."""
    from llama_index.core.schema import NodeWithScore, TextNode

    return NodeWithScore(
        node=TextNode(text=f"text of {source_id}", metadata={"source_id": source_id}),
        score=score,
    )


def _git_ready_repo(repo: Path) -> None:
    """``stale.txt`` from 2020 and ``recent.txt`` committed now."""
    (repo / "stale.txt").write_text("penguin stale")
    _commit(repo, "add", ".")
    _commit(
        repo,
        "commit",
        "-m",
        "stale c1",
        "--date=2020-01-01T00:00:00+00:00",
    )
    (repo / "recent.txt").write_text("penguin recent")
    _commit(repo, "add", "recent.txt")
    _commit(repo, "commit", "-m", "recent c2")


def test_git_rerank_lets_a_recent_chunk_beat_a_closer_stale_one(
    git_repo: Path,
) -> None:
    """The whole point of #144: recency outweighs a small cosine advantage."""
    _git_ready_repo(git_repo)
    ctx = retrieval._GitContext(repo=str(git_repo), base_path=str(git_repo))
    stale = _scored_node("stale.txt", 0.90)
    recent = _scored_node("recent.txt", 0.86)

    ordered, scored = retrieval._apply_git_rerank(
        [stale, recent],
        ctx,
        retrieval.GitRerankOptions(recency_weight=0.10, churn_weight=0.0),
        now_epoch=time.time(),
    )

    assert scored == 2
    assert [n.node.metadata["source_id"] for n in ordered] == [
        "recent.txt",
        "stale.txt",
    ]
    # The visible scores carry the boost, so the ranking is explainable.
    assert ordered[0].score > 0.86 + 0.09
    assert ordered[1].score == pytest.approx(0.90)


def test_git_rerank_author_weight_prefers_that_authors_chunk(git_repo: Path) -> None:
    (git_repo / "theirs.txt").write_text("penguin their")
    (git_repo / "mine.txt").write_text("penguin mine")
    _commit(git_repo, "add", ".")
    _commit(
        git_repo,
        "commit",
        "-m",
        "both",
        "--author=Second Author <second@test.com>",
    )
    # ``mine.txt`` last so the unweighted order is theirs, mine; make the
    # authorship signal the only difference by re-committing ``mine.txt`` alone.
    (git_repo / "mine.txt").write_text("penguin mine v2")
    _commit(git_repo, "commit", "-am", "mine again")

    ctx = retrieval._GitContext(repo=str(git_repo), base_path=str(git_repo))
    ordered, _ = retrieval._apply_git_rerank(
        [_scored_node("mine.txt", 0.80), _scored_node("theirs.txt", 0.80)],
        ctx,
        retrieval.GitRerankOptions(
            recency_weight=0.0,
            churn_weight=0.0,
            author="second@test.com",
            author_weight=0.2,
        ),
        now_epoch=time.time(),
    )

    assert ordered[0].node.metadata["source_id"] == "theirs.txt"
    assert ordered[0].score == pytest.approx(1.0)
    assert ordered[1].score == pytest.approx(0.80)


def test_git_rerank_enabled_reorders_and_reports_its_score_kind(
    tmp_path: Path, git_repo: Path
) -> None:
    _git_ready_repo(git_repo)
    cols = tmp_path / "cols"
    docs = [
        make_doc("stale.txt", ["penguin stale"]),
        make_doc("recent.txt", ["penguin recent"]),
    ]
    _build_files_at(cols, "c1", docs, git_repo)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_rerank=retrieval.GitRerankOptions(recency_weight=0.5, churn_weight=0.0),
        )

    out = res["c1"]
    assert out["scoreKind"] == GIT_RERANK_KIND
    assert out["gitRerank"] == {"applied": True, "scored": 2}
    assert [d["id"] for d in out["results"]] == ["recent.txt", "stale.txt"]
    scores = [d["matchedChunks"][0]["score"] for d in out["results"]]
    assert scores[0] > scores[1]


def test_git_rerank_runs_before_the_cross_encoder_which_keeps_the_score(
    tmp_path: Path, git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both opt-ins on: git decides ``top_n`` membership, the CE owns the score.

    The git pass must run BEFORE the cross-encoder. The CE replaces every score
    and truncates, so a blend applied afterwards could neither change membership
    nor survive in the output — yet the result would still claim
    ``scoreKind == "rerank"`` (review round 1, finding 1).
    """
    _git_ready_repo(git_repo)
    cols = tmp_path / "cols"
    docs = [
        make_doc("stale.txt", ["penguin stale"]),
        make_doc("recent.txt", ["penguin recent"]),
    ]
    _build_files_at(cols, "c1", docs, git_repo)

    seen: list[list[str]] = []

    def fake_rerank(nws, query, cfg):  # noqa: ANN001, ANN202
        seen.append([n.node.metadata["source_id"] for n in nws])
        # Mimic SentenceTransformerRerank: keep ``top_n``, replace the score.
        return [n.model_copy(update={"score": 0.42}) for n in nws[: cfg.top_n]]

    monkeypatch.setattr(
        retrieval,
        "resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=True, model="x", top_n=1),
    )
    monkeypatch.setattr(retrieval, "_apply_rerank", fake_rerank)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_rerank=retrieval.GitRerankOptions(recency_weight=5.0, churn_weight=0.0),
        )

    out = res["c1"]
    # A 5.0 recency bonus swamps any cosine gap: git's order is what the CE sees,
    # so its ``top_n`` membership is decided by the git pass, as documented.
    assert seen == [["recent.txt", "stale.txt"]]
    assert out["gitRerank"] == {"applied": True, "scored": 2}
    # The cross-encoder owns both the final score and the reported score kind.
    assert out["scoreKind"] == "rerank"
    assert [d["id"] for d in out["results"]] == ["recent.txt"]
    assert out["results"][0]["matchedChunks"][0]["score"] == pytest.approx(0.42)


GIT_RERANK_KIND = "git-rerank"


def test_git_rerank_off_does_no_git_work_and_leaves_output_unchanged(
    tmp_path: Path, git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git_ready_repo(git_repo)
    cols = tmp_path / "cols"
    docs = [
        make_doc("stale.txt", ["penguin stale"]),
        make_doc("recent.txt", ["penguin recent"]),
    ]
    _build_files_at(cols, "c1", docs, git_repo)

    with mock_embedding(embed_dim=8):
        before = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            ranking="dense",
        )

    def _no_git(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise AssertionError("no git work may happen when the re-rank is off")

    for name in ("repo_toplevel", "blame_lines", "recent_commit_count"):
        monkeypatch.setattr(retrieval.git_meta, name, _no_git)

    with mock_embedding(embed_dim=8):
        after = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            ranking="dense",
        )

    # Byte-for-byte identical, and no new key on the result.
    assert json.dumps(after, sort_keys=True) == json.dumps(before, sort_keys=True)
    assert "gitRerank" not in after["c1"]
    assert after["c1"]["scoreKind"] == "cosine"


def test_git_rerank_skip_is_reported_and_keeps_the_cosine_kind(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.txt").write_text("penguin")
    cols = tmp_path / "cols"
    _build_files_at(cols, "c1", [make_doc("a.txt", ["penguin"])], corpus)

    with mock_embedding(embed_dim=8):
        res = retrieval.search(
            "penguin",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            git_rerank=retrieval.GitRerankOptions(),
            ranking="dense",
        )

    assert res["c1"]["gitRerank"] == {
        "applied": False,
        "reason": "no-git-repository",
    }
    # Nothing was blended, so the reported score kind stays honest.
    assert res["c1"]["scoreKind"] == "cosine"
    assert [d["id"] for d in res["c1"]["results"]] == ["a.txt"]


@pytest.mark.parametrize("staged", [False, True])
def test_dirty_indexed_snapshot_omits_document_provenance_but_keeps_line_blame(
    git_repo: Path, staged: bool
) -> None:
    from types import SimpleNamespace

    path = git_repo / "initial.txt"
    path.write_text("edited\n")
    if staged:
        _commit(git_repo, "add", "initial.txt")
    node = SimpleNamespace(
        metadata={"source_id": "initial.txt", "modified_time": _mtime(path)}
    )
    ctx = retrieval._GitContext(repo=str(git_repo), base_path=str(git_repo))
    assert ctx.provenance(node) is None
    assert (
        retrieval._line_provenance(
            ctx, "initial.txt", {"start_line": 0, "end_line": 0}
        )["uncommitted"]
        is True
    )


def test_targeted_passages_come_from_loaded_documents_beyond_output_pool(
    tmp_path: Path,
) -> None:
    cols = tmp_path / "cols"
    _build(
        cols, "c1", [make_doc("src/main.py", ["alpha", "cap verified", "other detail"])]
    )
    with mock_embedding(embed_dim=8):
        result = retrieval.search(
            "alpha",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            max_docs=1,
            max_chunks=1,
            include_matched_chunks=True,
            evidence_mode="targeted",
        )["c1"]["results"][0]
    assert len(result["matchedChunks"]) == 1
    assert set(
        chunk["chunkNumber"] for chunk in result["supportingPassages"]
    ).isdisjoint(chunk["chunkNumber"] for chunk in result["matchedChunks"])
    assert any(
        chunk["content"]["indexedData"] == "cap verified"
        for chunk in result["supportingPassages"]
    )


def test_targeted_passages_use_the_matches_that_clear_the_floor(
    tmp_path: Path, monkeypatch
) -> None:
    from llama_index.core.schema import NodeWithScore
    from indexed.mcp.formatting import apply_relevance_floor

    cols = tmp_path / "cols"
    _build(
        cols, "c1", [make_doc("src/main.py", ["alpha", "alpha evidence", "other info"])]
    )

    def ranked(prepared, query, **options):
        [entry] = prepared
        scores = {"alpha": 0.9, "alpha evidence": 0.3, "other info": 0.2}
        return {
            entry.name: [
                NodeWithScore(node=node, score=scores[node.get_content()])
                for node in entry.collection.docs.values()
            ]
        }

    monkeypatch.setattr(retrieval, "_fuse_candidates", ranked)
    with mock_embedding(embed_dim=8):

        def find(floor, mode, *, rerank=False):
            return retrieval.search(
                "alpha",
                configs=[_cfg("c1")],
                collections_path=str(cols),
                max_chunks=3,
                include_matched_chunks=True,
                min_relevance=floor,
                evidence_mode=mode,
                rerank=rerank,
            )

        lead = find(0.6, "lead")["c1"]["results"][0]
        targeted_result = find(0.6, "targeted")
        targeted = targeted_result["c1"]["results"][0]
        assert targeted["matchedChunks"] == lead["matchedChunks"]
        [support] = targeted["supportingPassages"]
        assert support["content"]["indexedData"] == "alpha evidence"
        reported = apply_relevance_floor(targeted_result, 0.6)
        assert reported.rejected_hits == 2
        assert reported.results["c1"]["results"][0]["supportingPassages"] == [support]
        assert "supportingPassages" not in find(0.0, "targeted")["c1"]["results"][0]
        no_anchors = find(0.95, "targeted")
        assert "supportingPassages" not in no_anchors["c1"]["results"][0]
        assert apply_relevance_floor(no_anchors, 0.95).abstained

        def reranked(nodes, query, config):
            [witness] = nodes
            return [witness.model_copy(update={"score": 0.3})]

        monkeypatch.setattr(retrieval, "_apply_rerank", reranked)
        above = find(0.55, "targeted", rerank=True)
        assert above["c1"]["scoreKind"] == "rerank"
        assert above["c1"]["results"][0]["supportingPassages"] == [support]
        below = find(0.58, "targeted", rerank=True)
        assert apply_relevance_floor(below, 0.58).abstained
        assert "supportingPassages" not in below["c1"]["results"][0]


@pytest.mark.parametrize("bad_score", [float("nan"), float("inf"), None])
def test_ranking_options_fall_back_on_unusable_or_unavailable_model(
    tmp_path: Path, monkeypatch, bad_score
) -> None:
    cols = tmp_path / "cols"
    _build(
        cols, "c1", [make_doc(f"src/doc_{n}.py", ["alpha", "other"]) for n in range(12)]
    )
    seen = []

    def invalid(nodes, query, cfg):
        seen.append([node.node.metadata["source_id"] for node in nodes])
        if bad_score is None:
            raise FileNotFoundError("Cross-encoder model unavailable")
        return [nodes[0].model_copy(update={"score": bad_score}), *nodes[1:]]

    monkeypatch.setattr(retrieval, "_apply_rerank", invalid)
    with mock_embedding(embed_dim=8):
        result = retrieval.search(
            "src/doc_11.py",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            max_docs=1,
            max_chunks=1,
            prerank=True,
            rerank=True,
        )["c1"]
    assert seen and len(seen[0]) == len(set(seen[0])) == 8
    assert seen[0][0] == "src/doc_11.py"
    assert result["results"][0]["id"] == "src/doc_11.py"
    assert result["scoreKind"] == "hybrid"
    expected_reason = "unavailable" if bad_score is None else "unusable_scores"
    assert result["rankingStages"]["rerank"]["reason"] == expected_reason


def test_exact_candidates_require_a_qualified_issue_or_definition() -> None:
    from llama_index.core.schema import NodeWithScore, TextNode

    def node(source: str, text: str, **metadata) -> NodeWithScore:
        return NodeWithScore(
            node=TextNode(
                id_=source, text=text, metadata={"source_id": source, **metadata}
            ),
            score=0.5,
        )

    same_number = [node("team/api#42", "other"), node("team/cli#42", "api")]
    assert not retrieval.exact_candidates("#42", same_number, "github")
    assert set(retrieval.exact_candidates("team/api#42", same_number, "github")) == {
        "team/api#42"
    }
    assert not retrieval.exact_candidates("team/api#42", same_number[1:], "github")
    code = [
        node("src/other.py", "lookup()"),
        node("src/main.py", "def lookup():", start_line=0),
    ]
    assert set(
        retrieval.exact_candidates("definition of lookup", code, "localFiles")
    ) == {"src/main.py"}
    assert set(
        retrieval.exact_candidates("Where is lookup defined?", code, "localFiles")
    ) == {"src/main.py"}
    prose = [
        node(
            "request-scope.md",
            "scope",
            headings=["Scope"],
            url="file:///tmp/quarry/spec/request-scope.md",
        )
    ]
    assert set(
        retrieval.exact_candidates(
            "Explain `/tmp/quarry/spec/request-scope.md`", prose, "localFiles"
        )
    ) == {"request-scope.md"}


def test_rerank_preserves_sources_outside_the_global_shortlist(
    tmp_path: Path, monkeypatch
) -> None:
    cols = tmp_path / "cols"
    _build(cols, "c1", [make_doc(f"src/doc_{n}.py", ["alpha"]) for n in range(10)])
    _build(cols, "c2", [make_doc("src/other.py", ["other"])])
    witnessed = []

    def tied(nodes, query, cfg):
        witnessed.append([node.node.metadata["source_id"] for node in nodes])
        return [
            node.model_copy(update={"score": 0.6})
            for node in reversed(nodes[: cfg.top_n])
        ]

    monkeypatch.setattr(retrieval, "_apply_rerank", tied)
    with mock_embedding(embed_dim=8):
        result = retrieval.search(
            "alpha",
            configs=[_cfg("c1"), _cfg("c2")],
            collections_path=str(cols),
            max_docs=2,
            max_chunks=2,
            rerank=True,
        )
    assert len(witnessed[0]) == 8
    assert [doc["id"] for doc in result["c1"]["results"]] == witnessed[0][:2]
    assert [doc["id"] for doc in result["c2"]["results"]] == ["src/other.py"]
    assert result["c2"]["scoreKind"] == "hybrid"
    assert result["c2"]["rankingStages"]["rerank"]["reason"] == "outside_shortlist"


def test_ranking_toggles_override_config_independently(
    tmp_path: Path, monkeypatch
) -> None:
    from indexed.core.v2.config_models import CoreV2SearchConfig

    cols = tmp_path / "cols"
    _build(
        cols,
        "c1",
        [make_doc("src/main.py", ["alpha"]), make_doc("src/other.py", ["other"])],
    )
    search_config = CoreV2SearchConfig(prerank=True)
    rerank_config = CoreV2RerankConfig(enabled=True, model="test-ce")
    monkeypatch.setattr(retrieval, "resolve_search_config", lambda: search_config)
    monkeypatch.setattr(retrieval, "resolve_rerank_config", lambda: rerank_config)
    monkeypatch.setattr(retrieval, "_apply_rerank", lambda nodes, query, cfg: nodes)

    with mock_embedding(embed_dim=8):
        for prerank, rerank in (
            (False, False),
            (False, None),
            (None, False),
            (None, None),
        ):
            raw = retrieval.search(
                "src/main.py",
                configs=[_cfg("c1")],
                collections_path=str(cols),
                prerank=prerank,
                rerank=rerank,
            )["c1"]
            if prerank is False and rerank is False:
                assert "rankingStages" not in raw
            else:
                stages = raw["rankingStages"]
                assert stages["prerank"]["applied"] is (prerank is None)
                assert stages["rerank"]["applied"] is (rerank is None)
            assert raw["scoreKind"] == ("rerank" if rerank is None else "hybrid")
    assert search_config.prerank and rerank_config.enabled


@pytest.mark.parametrize("rerank", [False, True])
def test_prerank_floor_keeps_a_relevant_result_with_one_slot(
    tmp_path, monkeypatch, rerank
):
    from indexed.mcp.formatting import apply_relevance_floor

    cols = tmp_path / "cols"
    _build(
        cols,
        "c1",
        [
            make_doc("ordinary.py", ["strong match"]),
            make_doc("named.py", ["weak match"]),
        ],
    )
    prepare = retrieval._prepare

    def scored(*args, **kwargs):
        prepared = prepare(*args, **kwargs)
        for hit in prepared.nodes:
            hit.score = 0.9 if hit.node.metadata["source_id"] == "ordinary.py" else 0.2
        prepared.nodes.sort(key=lambda hit: -hit.score)
        return prepared

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("cross-encoder unavailable")

    monkeypatch.setattr(retrieval, "_prepare", scored)
    monkeypatch.setattr(retrieval, "_apply_rerank", unavailable)
    with mock_embedding(embed_dim=8):
        result = retrieval.search(
            "look up named.py",
            configs=[_cfg("c1")],
            collections_path=str(cols),
            max_docs=1,
            max_chunks=1,
            ranking="dense",
            prerank=True,
            rerank=rerank,
            include_matched_chunks=True,
        )
    outcome = apply_relevance_floor(result, 0.45)
    assert not outcome.abstained
    assert outcome.results["c1"]["results"][0]["id"] == "ordinary.py"
