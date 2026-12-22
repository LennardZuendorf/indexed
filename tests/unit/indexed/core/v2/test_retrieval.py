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

        def __init__(self, *, model: str, top_n: int) -> None:
            _FakeRerank.seen = {"model": model, "top_n": top_n}
            self._top_n = top_n

        def postprocess_nodes(self, nodes, *, query_str=None, query_bundle=None):  # noqa: ANN001, ANN002, ANN003, ANN202
            # Reverse (so order provably changes) and truncate to top_n.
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
        def __init__(self, *, model: str, top_n: int) -> None:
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


@pytest.fixture
def exact_window(tmp_path, monkeypatch, request):
    from math import sqrt

    from llama_index.core.embeddings import MockEmbedding
    from llama_index.core.vector_stores.simple import SimpleVectorStore

    cols = tmp_path / "cols"
    param = getattr(request, "param", False)
    # An error code isolates typed evidence from the version-literal lift.
    literal = "ERR_SYNC" if param == "error" else "v0.3.2"
    texts = {
        "dense": ("Deployment procedures", 0.73),
        "decoy": (
            "# Rivet v0.3.2.1 release"
            if param is True
            else f"An example mentions {literal} somewhere.",
            0.72,
        ),
        "gold": (
            "ERR_SYNC means the replica lagged."
            if param == "error"
            else "# Rivet v0.3.2 release",
            0.60,
        ),
    }
    query_calls = []
    requests = []

    class FixedEmbedding(MockEmbedding):
        def _get_text_embedding(self, text):
            cosine = next(
                (score for content, score in texts.values() if content in text), 1.0
            )
            return [cosine, sqrt(1 - cosine**2)]

        def _get_query_embedding(self, query):
            query_calls.append(query)
            return [1.0, 0.0]

    monkeypatch.setattr(
        "indexed.core.v2.embedding.local.build_embed_model",
        lambda cfg: FixedEmbedding(embed_dim=2),
    )
    ingestion.create(
        [_cfg("exact")],
        use_cache=False,
        connector_factory=make_connector_factory(
            [make_doc(doc_id, [text]) for doc_id, (text, _) in texts.items()]
        ),
        collections_path=str(cols),
    )
    vector_query = SimpleVectorStore.query

    def query_with_trace(self, query, **kwargs):
        result = vector_query(self, query, **kwargs)
        requests.append((query, result))
        return result

    monkeypatch.setattr(SimpleVectorStore, "query", query_with_trace)
    monkeypatch.setattr(retrieval, "_OVERFETCH_CEILING", 1)
    return cols, query_calls, requests


@pytest.mark.parametrize("exact_window", ["error"], indirect=True)
def test_hybrid_recovers_both_persisted_vectors_before_clipping(exact_window):
    cols, query_calls, requests = exact_window
    query = "What does ERR_SYNC mean?"
    dense = retrieval.search(
        query, collections_path=str(cols), ranking="dense", max_chunks=3, rerank=False
    )
    dense_query, dense_result = requests.pop()
    assert dense["exact"]["results"]
    query_calls.clear()

    hybrid = retrieval.search(
        query,
        collections_path=str(cols),
        ranking="hybrid",
        max_chunks=1,
        score_threshold=0.1,
        rerank=False,
    )

    assert [doc["id"] for doc in hybrid["exact"]["results"]] == ["gold"]
    assert query_calls == [query]
    assert len(requests) == 2
    ordinary, ordinary_result = requests[0]
    restricted, restricted_result = requests[1]
    assert set(ordinary.node_ids) == {
        "dense::chunk_0",
        "decoy::chunk_0",
        "gold::chunk_0",
    }
    assert ordinary_result.ids == ["dense::chunk_0"]
    assert restricted.query_embedding is ordinary.query_embedding
    assert restricted.query_embedding == dense_query.query_embedding
    assert restricted.mode == ordinary.mode
    assert set(restricted.node_ids) == {"decoy::chunk_0", "gold::chunk_0"}
    assert restricted.similarity_top_k == 2
    assert restricted_result.ids == ["decoy::chunk_0", "gold::chunk_0"]
    dense_scores = dict(zip(dense_result.ids, dense_result.similarities, strict=True))
    assert restricted_result.similarities == pytest.approx(
        [dense_scores[node_id] for node_id in restricted_result.ids]
    )


@pytest.mark.parametrize("exact_window", ["error"], indirect=True)
@pytest.mark.parametrize(
    ("gold_vector", "threshold", "expected_gold"),
    [
        ([-0.6, 0.8], 0.0, False),
        ([0.0, 1.0], 0.0, True),
        (None, 0.1, False),
        ([0.0, 0.0], 0.1, False),
    ],
    ids=["negative-at-zero", "equal-to-zero", "absent", "nonfinite"],
)
@pytest.mark.filterwarnings(
    "ignore:invalid value encountered in scalar divide:RuntimeWarning"
)
def test_exact_recovery_requires_an_eligible_raw_cosine(
    exact_window, gold_vector, threshold, expected_gold
):
    cols, _, requests = exact_window
    path = cols / "exact" / "storage" / "default__vector_store.json"
    data = json.loads(path.read_text())
    vectors = data["embedding_dict"]
    if gold_vector is None:
        del vectors["gold::chunk_0"]
    elif any(gold_vector):
        vectors["gold::chunk_0"] = gold_vector
    path.write_text(json.dumps(data))

    query = "What does ERR_SYNC mean?"
    prepared = retrieval._prepare(
        cols,
        "exact",
        query,
        max_chunks=1,
        score_threshold=threshold,
        embed_cache={},
        changed_since=None,
        git_provenance=None,
        git_line_blame=None,
        git_rerank=None,
        query_bundles={},
    )
    if gold_vector == [0.0, 0.0]:
        # A NaN in the ordinary heap can change which node is in its window.
        prepared.index.vector_store.data.embedding_dict["gold::chunk_0"] = gold_vector
    result = retrieval._fuse_candidates(
        [prepared], query, max_chunks=3, allow_lexical_only=threshold == 0.0
    )
    scores = {
        row.node.node_id: row.score for row in result["exact"] if row.score is not None
    }
    assert len(requests) == 2
    assert requests[1][0].similarity_top_k == 2
    if expected_gold:
        assert 0.15 <= scores["gold::chunk_0"] <= 0.17
    else:
        # Explicit zero still allows the prior lexical-only route.
        assert scores.get("gold::chunk_0", 0.0) <= 0.02


def _set_exact_manifest(collection, **changes):
    path = collection / "manifest.json"
    data = json.loads(path.read_text())
    data.update(changes)
    path.write_text(json.dumps(data))


@pytest.mark.parametrize(
    ("ref", "threshold", "wanted"),
    [("HEAD", 0.1, ["gold"]), ("invalid-ref", 0.1, ["dense"]), ("HEAD", 0.7, [])],
)
def test_exact_recovery_matches_git_scope_before_raw_threshold(
    exact_window, git_repo, ref, threshold, wanted, monkeypatch
):
    cols, _, requests = exact_window
    _set_exact_manifest(
        cols / "exact", reader={"type": "localFiles", "basePath": str(git_repo)}
    )
    for name in ("gold", "decoy", "dense"):
        (git_repo / name).write_text("initial")
    _commit(git_repo, "add", "gold", "decoy", "dense")
    _commit(git_repo, "commit", "-m", "add sources")
    (git_repo / "gold").write_text("changed")
    monkeypatch.setattr(retrieval, "_signal_boost", lambda *args: 0.9)

    result = retrieval.search(
        "What changed in v0.3.2?",
        collections_path=str(cols),
        ranking="hybrid",
        max_chunks=1,
        score_threshold=threshold,
        changed_since=ref,
        git_rerank=retrieval.GitRerankOptions(),
        rerank=False,
    )["exact"]

    assert [doc["id"] for doc in result["results"]] == wanted
    if ref == "HEAD":
        assert result["gitFilter"] == {"ref": ref, "applied": True}
        assert len(requests) == 2
        assert requests[1][0].node_ids == ["gold::chunk_0"]
    else:
        assert result["gitFilter"]["reason"] == "unknown-ref"
        assert len(requests) == 1


@pytest.mark.parametrize("exact_window", ["error"], indirect=True)
def test_recovery_keeps_collection_local_ids_and_skips_mixed_models(exact_window):
    from shutil import copytree

    cols, query_calls, requests = exact_window
    copytree(cols / "exact", cols / "collision")
    _set_exact_manifest(cols / "collision", collectionName="collision")

    def search(configs=None):
        return retrieval.search(
            "What does ERR_SYNC mean?",
            configs=configs,
            collections_path=str(cols),
            ranking="hybrid",
            max_chunks=1,
            score_threshold=0.1,
            rerank=False,
        )

    selected = search([_cfg("exact")])
    assert list(selected) == ["exact"]
    assert [doc["id"] for doc in selected["exact"]["results"]] == ["gold"]
    assert len(requests) == 2
    requests.clear()
    query_calls.clear()

    both = search()
    assert set(both) == {"exact", "collision"}
    assert {
        name: [doc["id"] for doc in result["results"]] for name, result in both.items()
    } == {"exact": ["gold"], "collision": ["gold"]}
    assert len(requests) == 4
    assert query_calls == ["What does ERR_SYNC mean?"]
    requests.clear()

    path = cols / "collision" / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["engine"]["embedding"]["model"] = "other-embedding-model"
    path.write_text(json.dumps(manifest))
    mixed = search()
    assert all(
        result["ranking"]["reason"] == "mixed-embedding-models"
        for result in mixed.values()
    )
    assert all(
        [doc["id"] for doc in result["results"]] == ["dense"]
        for result in mixed.values()
    )
    assert len(requests) == 2


@pytest.mark.parametrize("exact_window", [True], ids=["wrong-version"], indirect=True)
@pytest.mark.parametrize(
    ("configured", "override", "floor", "max_docs", "max_chunks", "protected", "runs"),
    [
        (False, True, 0.45, 3, 3, True, False),
        (False, True, None, 3, 3, True, False),
        (True, None, 0.45, 3, 3, True, False),
        (True, None, "just-above", 3, 3, False, True),
        (True, None, 0.45, 1, 1, False, True),
        (True, None, 0.45, 1, 3, False, True),
        (True, False, 0.45, 3, 3, False, False),
        (False, None, 0.45, 3, 3, False, False),
    ],
)
def test_facade_protects_the_whole_hybrid_scope_only_for_a_surviving_passage(
    exact_window,
    monkeypatch,
    configured,
    override,
    floor,
    max_docs,
    max_chunks,
    protected,
    runs,
):
    from math import inf, nextafter

    from indexed.core import engine

    cols, _, _ = exact_window
    ingestion.create(
        [_cfg("ordinary")],
        use_cache=False,
        connector_factory=make_connector_factory(
            [make_doc("other", ["Network guide"])]
        ),
        collections_path=str(cols),
    )
    monkeypatch.setattr(retrieval, "_OVERFETCH_CEILING", 10)
    monkeypatch.setattr(
        retrieval,
        "resolve_rerank_config",
        lambda: CoreV2RerankConfig(enabled=configured),
    )
    # Put the wrong-version passage above gold before reranking only for a one-document cap.
    store = cols / "exact" / "storage" / "default__vector_store.json"
    if max_docs == 1:
        data = json.loads(store.read_text())
        data["embedding_dict"]["decoy::chunk_0"] = [1.0, 0.0]
        store.write_text(json.dumps(data))
    calls = []

    def rerank(nodes, query, cfg):
        calls.append([row.node.node_id for row in nodes])
        winner = max(nodes, key=lambda row: row.node.node_id.startswith("decoy"))
        return [type(winner)(node=winner.node, score=8.0)]

    monkeypatch.setattr(retrieval, "_apply_rerank", rerank)
    if floor == "just-above":
        raw = engine.search(
            "What changed in v0.3.2?",
            collections_path=str(cols),
            ranking="hybrid",
            max_docs=max_docs,
            max_chunks=max_chunks,
            rerank=False,
        )
        exact = raw["exact"]["results"][0]
        assert exact["id"] == "gold"
        floor = nextafter(exact["matchedChunks"][0]["score"], inf)
    results = engine.search(
        "What changed in v0.3.2?",
        collections_path=str(cols),
        ranking="hybrid",
        max_docs=max_docs,
        max_chunks=max_chunks,
        include_matched_chunks=True,
        rerank=override,
        presentation_floor=floor,
    )
    assert set(results) == {"exact", "ordinary"}
    assert len(calls) == (2 if runs else 0)
    for result in results.values():
        assert result["scoreKind"] == ("rerank" if runs else "hybrid")
        assert result.get("crossEncoderRerank") == (
            {"applied": False, "reason": "protected-exact-evidence"}
            if protected
            else None
        )
    exact = results["exact"]["results"]
    if runs:
        assert exact[0]["id"] == "decoy"
        assert exact[0]["matchedChunks"][0]["score"] == 8.0
    else:
        assert exact[0]["id"] == "gold"


def test_wrong_package_same_version_runs_requested_reranker(exact_window, monkeypatch):
    from indexed.core import engine

    cols, _, _ = exact_window
    monkeypatch.setattr(retrieval, "_OVERFETCH_CEILING", 10)
    calls = []

    def rerank(nodes, query, cfg):
        calls.append(nodes)
        return [type(row)(node=row.node, score=8.0) for row in nodes]

    monkeypatch.setattr(retrieval, "_apply_rerank", rerank)
    result = engine.search(
        "Other v0.3.2 release notes",
        collections_path=str(cols),
        ranking="hybrid",
        rerank=True,
        presentation_floor=0.45,
        include_matched_chunks=True,
    )["exact"]
    assert len(calls) == 1
    assert result["scoreKind"] == "rerank"
    assert "crossEncoderRerank" not in result
    # The named version still lifts the page; only rerank protection needs the owner.
    assert [row.score for row in calls[0] if row.node.node_id == "gold::chunk_0"] == [
        pytest.approx(0.60 + 0.15, abs=0.021)
    ]


def test_jira_private_description_role_stays_out_of_search_and_expand(tmp_path: Path):
    from indexed.core.engine import expand
    from indexed.core.v2.services.expand_service import expand_document
    from indexed.mcp.formatting import build_search_payload
    from indexed.protocols.models import JIRA_DESCRIPTION_MARKER

    base_url = "https://tracker.test/team"
    key = "OPS-73"
    text = "The worker deadlocks while moving a junction."
    doc = make_doc(
        key,
        [f"{key} : Correct sorted junction table", text],
        url=f"{base_url}/browse/{key}",
    )
    doc["chunks"][1]["metadata"] = {
        JIRA_DESCRIPTION_MARKER: True,
        "headings": ["Junction moves"],
    }
    factory = make_connector_factory([doc], {"type": "jiraCloud", "baseUrl": base_url})
    connector = factory(None)
    connector.converter.convert_for_v2 = connector.converter.convert
    cols = str(tmp_path / "cols")
    with mock_embedding(embed_dim=8):
        ingestion.create(
            [
                SourceConfig(
                    name="jira-ops", type="jiraCloud", base_url_or_path=base_url
                )
            ],
            use_cache=False,
            connector_factory=lambda _: connector,
            collections_path=cols,
        )
        raw = {
            ranking: retrieval.search(
                key,
                collections_path=cols,
                ranking=ranking,
                rerank=False,
                include_matched_chunks=True,
                include_full_text=True,
                include_all_chunks=True,
            )
            for ranking in ("dense", "hybrid")
        }

    for mode, results in raw.items():
        doc_result = results["jira-ops"]["results"][0]
        matched = next(
            chunk for chunk in doc_result["matchedChunks"] if chunk["chunkNumber"] == 1
        )
        assert matched["content"]["indexedData"] == text
        assert matched["content"]["metadata"]["source_id"] == key
        assert matched["content"]["metadata"]["headings"] == ["Junction moves"]
        assert doc_result["allChunks"][1]["metadata"] == {
            "headings": ["Junction moves"]
        }
        assert doc_result["text"].endswith(text)
        assert JIRA_DESCRIPTION_MARKER not in json.dumps(results)
        if mode == "dense":
            assert matched["score"] == pytest.approx(1.0)

        payload = build_search_payload(results, key)
        assert JIRA_DESCRIPTION_MARKER not in json.dumps(payload)
        hit = next(hit for hit in payload["documents"][0]["hits"] if hit["chunk"] == 1)
        assert hit["locator"] == {"kind": "headings", "headings": ["Junction moves"]}
        expanded = expand(hit["ref"], collections_path=cols, before=1, after=0)
        anchor = next(chunk for chunk in expanded["chunks"] if chunk["role"] == "match")
        assert (anchor["chunk"], anchor["text"], anchor["locator"]) == (
            1,
            text,
            hit["locator"],
        )
        assert JIRA_DESCRIPTION_MARKER not in json.dumps(expanded)

    window = expand_document("jira-ops", key, collections_path=cols)
    assert window is not None
    assert window.chunks[1].metadata == {"headings": ["Junction moves"]}
