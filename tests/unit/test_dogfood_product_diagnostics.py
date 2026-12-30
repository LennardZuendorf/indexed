"""Exercise the ranking trace without loading model weights or a live store."""

import importlib
from pathlib import Path
from types import SimpleNamespace

from llama_index.core.schema import NodeWithScore, TextNode
import pytest

from indexed.core.v2 import retrieval, search_policy
from indexed.core.v2.config_models import CoreV2RerankConfig
from indexed.core.v2.manifest import HYBRID_SCORE_KIND, RERANK_SCORE_KIND


@pytest.fixture
def diagnostics(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "eval" / "dogfood"))
    return importlib.import_module("product_diagnostics")


def scored(document, score, text="body"):
    node = TextNode(
        id_=document,
        text=text,
        metadata={"source_id": document, "chunk_number": 1, "start_line": 1},
    )
    return NodeWithScore(node=node, score=score)


def test_trace_keeps_baseline_cap_and_expands_only_diagnostic_shortlist(
    diagnostics, monkeypatch, tmp_path
):
    names = list(diagnostics.COLLECTIONS)
    source = SimpleNamespace(type="files")
    embed = SimpleNamespace(provider="local", base_url=None, model="fixture")
    manifest = SimpleNamespace(
        reader=source,
        engine=SimpleNamespace(embedding=embed, score_kind=HYBRID_SCORE_KIND),
    )
    pools = {
        name: [scored(f"{name}-{i}", 0.9 - i / 100) for i in range(4)] for name in names
    }

    def prepare(base, name, query, **kwargs):
        return retrieval._Prepared(name, manifest, None, pools[name], None, None, None)

    def fuse(prepared, query, *, max_chunks, allow_lexical_only):
        return {entry.name: pools[entry.name][:max_chunks] for entry in prepared}

    def finish(prepared, nodes, query, **kwargs):
        return {
            "rankingStages": kwargs["ranking_stages"],
            "scoreKind": RERANK_SCORE_KIND
            if kwargs["neural_applied"]
            else HYBRID_SCORE_KIND,
            "results": [],
        }

    def rank(nodes, query, config):
        for node in nodes:
            node.score = -1.0
        return nodes[: config.top_n]

    def retrieve(client, query, prerank, rerank):
        return retrieval._search_pool(
            tmp_path,
            names,
            query,
            "hybrid",
            retrieval._SearchOptions(
                max_docs=2,
                max_chunks=2,
                score_threshold=0,
                include_matched_chunks=True,
                include_full_text=False,
                include_all_chunks=False,
                query_vectors=retrieval._QueryVectors(query),
                rerank_cfg=CoreV2RerankConfig(enabled=rerank),
                changed_since=None,
                git_provenance=False,
                git_line_blame=False,
                git_rerank=None,
                prerank=prerank,
                min_relevance=diagnostics.FLOOR,
            ),
        )

    monkeypatch.setattr(retrieval, "_prepare", prepare)
    monkeypatch.setattr(retrieval, "_fuse_candidates", fuse)
    monkeypatch.setattr(retrieval, "_finish", finish)
    monkeypatch.setattr(retrieval, "_apply_rerank", rank)
    monkeypatch.setattr(diagnostics, "retrieve", retrieve)
    narrow = search_policy.RERANK_CANDIDATES
    _, initial, _, _, base = diagnostics.trace_arm(None, "fixture", "hybrid", narrow)
    _, neural_pool, _, _, neural = diagnostics.trace_arm(
        None, "fixture", "rerank", narrow
    )
    _, wider_pool, _, _, wider = diagnostics.trace_arm(
        None, "fixture", "diagnostic-wide-rerank", 12
    )

    assert initial == neural_pool == wider_pool == pools
    assert all(len(pool) == 4 for pool in initial.values())
    assert all(len(stage["before_grouping"]) == 2 for stage in base["stages"].values())
    assert not base["model_pairs"]
    assert len(neural["model_pairs"]) == narrow
    assert len(wider["model_pairs"]) == 12
    assert wider["model_pairs"][:narrow] == neural["model_pairs"]
    assert all(pair["input"]["score"] > 0 for pair in wider["model_pairs"])
    assert all(pair["model_score"] == -1 for pair in wider["model_pairs"])
    assert search_policy.RERANK_CANDIDATES == narrow


def test_exact_opportunity_distinguishes_floor_and_pool_membership(diagnostics):
    name = next(
        name for name, source in diagnostics.COLLECTIONS.items() if source == "repo"
    )
    below = scored("low.py", 0.2, "def target(): low_passage")
    outside = scored("out.py", None, "def target(): stored_passage")
    collections = {
        name: SimpleNamespace(
            manifest=SimpleNamespace(reader=SimpleNamespace(type="files")),
            docs={node.node.node_id: node.node for node in (below, outside)},
        )
    }
    claim = {"source": "repo", "id": "out.py", "contains": ["stored_passage"]}
    case = {"query": "Where is target defined?", "evidence": [claim]}
    result = diagnostics.exact_opportunity(
        case, collections, {name: [below]}, {"documents": []}, 5
    )

    low, out = result["scoped_exact_witnesses"]
    assert low["document_in_fused_pool"]
    assert low["fused_exact_chunk"]["score"] == 0.2
    assert low["fused_exact_chunk_clearing_floor"] is None
    assert out["fused_exact_chunk"] is None
    assert result["outside_fused_pool"] == [{"collection": name, "document": "out.py"}]
    assert result["unscored_injection"] == {
        "witnesses": [{"source": "repo", "document": "out.py", "chunk": 1}],
        "witnessed_claims": [claim],
    }
    assert result["additional_claims_available_in_stored_exact_documents"] == [claim]
