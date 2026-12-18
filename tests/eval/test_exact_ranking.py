"""Frozen #463 inputs and baseline ranking arithmetic."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path("eval/exact")


def test_frozen_inputs():
    from indexed.eval.exact import load_fixture

    freeze, cases, _ = load_fixture(ROOT)
    assert [case["id"] for case in cases if case["set"] == "smoke"] == [
        f"{prefix}{number}" for prefix in "VIES" for number in range(1, 5)
    ]
    for kind in ("version", "issue", "error", "symbol"):
        release = [
            case for case in cases if case["set"] == "release" and case["class"] == kind
        ]
        assert sum(bool(case["relevant"]) for case in release) >= 12
        assert sum(not case["relevant"] for case in release) >= 8
    assert freeze["floor"] == 0.45


@pytest.mark.parametrize("damage", ["byte", "duplicate", "anchor"])
def test_fixture_tampering_is_rejected(damage, tmp_path):
    import shutil

    from indexed.eval.exact import load_fixture

    root = tmp_path / "exact"
    shutil.copytree(ROOT, root)
    freeze_path = root / "freeze.json"
    freeze = json.loads(freeze_path.read_bytes())
    cases_path = root / "cases.json"
    cases = json.loads(cases_path.read_bytes())
    if damage == "byte":
        path = root / freeze["documents"][0]["path"]
        path.write_bytes(path.read_bytes() + b"\n")
    else:
        if damage == "duplicate":
            cases.append(cases[0])
        else:
            cases[0]["relevant"][0]["anchor"] = "missing anchor"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        freeze["cases_sha256"] = sha256(cases_path.read_bytes()).hexdigest()
        freeze_path.write_text(json.dumps(freeze), encoding="utf-8")
    with pytest.raises(
        ValueError,
        match={"byte": "hash", "duplicate": "duplicate", "anchor": "anchor"}[damage],
    ):
        load_fixture(root)


@pytest.mark.parametrize(
    ("second_base", "second_self_base", "error"),
    [
        (
            "https://jira.example.test/context",
            "https://jira.example.test/context",
            None,
        ),
        (
            "https://other.example.test/context",
            "https://other.example.test/context",
            "one configured base",
        ),
        (
            "https://jira.example.test/context",
            "https://jira.example.test/other",
            "Conflicting",
        ),
        (
            "https://jira.example.test/context",
            "https://other.example.test/context",
            "Conflicting",
        ),
        (
            "https://user@jira.example.test/context",
            "https://jira.example.test/context",
            "Invalid",
        ),
        (
            "https://JIRA.EXAMPLE.TEST:443/%63ontext",
            "https://jira.example.test/context",
            None,
        ),
        (
            "https://jira.example.test/Context",
            "https://jira.example.test/Context",
            "one configured base",
        ),
        *[
            (base, base, "Invalid")
            for base in (
                "https://jira.example.test/context/../context",
                "https://jira.example.test/context/%2e%2e",
                "https://jira.example.test/con%2ftext",
                "https://jira.example.test/con%5ctext",
                "https://jira.example.test/con%252ftext",
                "https://jira.example.test/con//text",
                "https://jira..example.test/context",
                "https://jira.example.test:/context",
                "https://jira.example.test:65536/context",
                "https://jira.example.test/context?",
                "https://jira.example.test/context#",
            )
        ],
    ],
)
def test_recorded_jira_base_requires_collection_wide_origin_and_context(
    tmp_path, second_base, second_self_base, error
):
    from indexed.eval.exact import _recorded_jira_base

    base = "https://jira.example.test/context"
    documents = []
    for key, browse_base, self_base in (
        ("APP-1", base, base),
        ("APP-2", second_base, second_self_base),
    ):
        fixture_path = f"{key}.json"
        (tmp_path / fixture_path).write_text(
            json.dumps({"key": key, "self": f"{self_base}/rest/api/3/issue/{key}"}),
            encoding="utf-8",
        )
        documents.append(
            {"id": key, "url": f"{browse_base}/browse/{key}", "path": fixture_path}
        )

    if error is None:
        assert _recorded_jira_base(tmp_path, documents) == base
    else:
        with pytest.raises(ValueError, match=error):
            _recorded_jira_base(tmp_path, documents)


def test_recorded_jira_base_rejects_mismatched_issue_key(tmp_path):
    from indexed.eval.exact import _recorded_jira_base

    base = "https://jira.example.test"
    (tmp_path / "issue.json").write_text(
        json.dumps({"key": "app-1", "self": f"{base}/rest/api/3/issue/1001"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Conflicting"):
        _recorded_jira_base(
            tmp_path,
            [{"id": "APP-1", "url": f"{base}/browse/APP-1", "path": "issue.json"}],
        )


def test_public_document_order_and_global_full_precision_passage_order():
    from indexed.eval.exact import score_case

    def hit(node, relevance, text, *, identity=False):
        return {
            "node": node,
            "relevance": relevance,
            "text": text,
            "identity": identity,
        }

    # First document's second passage interleaves with later documents. Public
    # documents already reflect identity evidence and keep their original order.
    documents = [
        {"collection": "b", "id": "same"},
        {"collection": "a", "id": "same"},
        *({"collection": "a", "id": f"d{number}"} for number in range(3, 7)),
    ]
    passages = {
        ("b", "same"): [
            hit("id-only", 0.99, "title", identity=True),
            hit("b1", 0.51, "b"),
        ],
        ("a", "same"): [hit("a1", 0.61, "a"), hit("a2", 0.510001, "second")],
        ("a", "d3"): [hit("n3", 0.53, "third")],
        ("a", "d4"): [hit("n4", 0.51, "fourth")],
        ("a", "d5"): [hit("n5", 0.50, "fifth")],
        ("a", "d6"): [hit("n6", 0.49, "sixth")],
    }
    payload = {"documents": documents, "sources": []}
    case = {
        "id": "test",
        "scope": ["a", "b"],
        "distractors": [],
        "relevant": [
            {"collection": "a", "id": "d6", "anchor": "b"},
        ],
    }
    # Rank 6 for both by changing the passage list to have five distinct
    # content passes ahead of the same-source gold.
    passages[("a", "d6")] = [hit("n6", 0.505, "b")]
    result = score_case(case, payload, passages)
    assert result["documents"]["rank"] == 6
    assert result["passages"]["rank"] == 6
    assert result["documents"]["hit_at_5"] == result["passages"]["hit_at_5"] == 0
    assert result["documents"]["mrr_at_5"] == result["passages"]["mrr_at_5"] == 0
    assert [row["node"] for row in result["ranked_passages"]] == [
        "a1",
        "n3",
        "a2",
        "n4",
        "b1",
        "n6",
        "n5",
    ]

    case["relevant"] = [{"collection": "a", "id": "d5", "anchor": "fifth"}]
    passages[("a", "d5")] = [hit("n5", 0.511, "fifth")]
    passages[("a", "same")].pop()
    result = score_case(case, payload, passages)
    assert result["documents"]["mrr_at_5"] == 0.2
    case["relevant"] = [{"collection": "b", "id": "same", "anchor": "b"}]
    result = score_case(case, payload, passages)
    assert result["passages"]["mrr_at_5"] == 0.2


@pytest.mark.parametrize(
    ("sources", "documents", "abstained", "status"),
    [
        (
            [{"status": "ok"}],
            [{"collection": "wiki", "id": "decoy"}],
            False,
            "wrong_answer",
        ),
        ([{"status": "ok"}], [], True, "abstained"),
        ([{"status": "ok"}], [], False, "no_match"),
        ([{"status": "empty"}], [], False, "empty"),
        ([{"status": "failed"}], [], False, "error"),
    ],
)
def test_negative_outcomes_remain_distinct(sources, documents, abstained, status):
    from indexed.eval.exact import score_case

    case = {
        "id": "negative",
        "scope": ["wiki"],
        "distractors": [
            {"collection": "wiki", "id": "decoy"},
        ],
        "relevant": [],
    }
    result = score_case(
        case, {"documents": documents, "sources": sources, "abstained": abstained}, {}
    )
    assert result["status"] == status
    assert result["abstained"] is abstained
    assert result["distractor_admitted"] is (status == "wrong_answer")


def test_failed_answerable_case_counts_as_a_miss():
    from indexed.eval.exact import aggregate

    hit = {"rank": 1, "hit_at_1": 1, "hit_at_5": 1, "mrr_at_5": 1}
    miss = {"rank": None, "hit_at_1": 0, "hit_at_5": 0, "mrr_at_5": 0}
    rows = [
        {
            "answerable": True,
            "status": status,
            "documents": metrics,
            "passages": metrics,
            "scope_violations": [],
        }
        for status, metrics in [("scored", hit), ("scored", miss), ("error", hit)]
    ]
    result = aggregate(rows)
    assert result["answerable"] == 3
    assert result["documents"]["hit_at_1"] == 1 / 3
    assert result["passages"]["mrr_at_5"] == 1 / 3


def test_smoke_tracker_records_the_own_key_and_a_distinct_near_key():
    from indexed.eval.exact import load_fixture

    freeze, cases, docs = load_fixture(ROOT)
    assert freeze["studies"]["smoke"] == "smoke-v2"
    case = next(row for row in cases if row["id"] == "I1")
    gold = case["relevant"][0]
    assert gold["id"] == "SYNC-127"
    coll = gold["collection"]
    assert docs[(coll, "SYNC-1270")]["url"].endswith("/browse/SYNC-1270")
    assert coll in case["scope"]
    site_record = json.loads((ROOT / docs[(coll, "SYNC-127")]["path"]).read_bytes())
    assert site_record["key"] == "SYNC-127"
    assert gold["anchor"] in site_record["fields"]["description"]


def test_same_source_decoy_keeps_the_two_identifiers_in_separate_chunks():
    import re

    from indexed.parsing.code_chunker import CodeChunker

    path = ROOT / "corpus" / "smoke-code" / "orbit" / "manifest_notes.py"
    chunks = CodeChunker().chunk_file(path)
    terms = [
        set(re.findall(r"\b(?:resolve_manifest|ManifestError)\b", chunk.text))
        for chunk in chunks
    ]
    assert {"resolve_manifest"} in terms
    assert {"ManifestError"} in terms
    assert {"resolve_manifest", "ManifestError"} not in terms


def test_stage_trace_uses_actual_fusion_order_and_distinguishes_dense_fetch(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from typing import Any

    from llama_index.core.schema import NodeWithScore, TextNode

    from indexed.core import engine
    from indexed.core.v2 import retrieval
    from indexed.core.v2.config_models import CoreV2RerankConfig
    from indexed.eval.exact import run_query

    def node(name, relevance):
        return NodeWithScore(
            node=TextNode(
                id_=name,
                text="needle",
                metadata={"source_id": name, "collection": "wiki"},
            ),
            score=relevance,
        )

    fetched = [node("best", 0.63), node("middle", 0.53), node("low", 0.43)]
    prepared: Any = SimpleNamespace(
        name="wiki",
        nodes=fetched,
        manifest=SimpleNamespace(
            engine=SimpleNamespace(
                embedding=SimpleNamespace(model="model"), score_kind="cosine"
            ),
            reader=SimpleNamespace(type="localFiles", base_url_or_path=""),
        ),
        index=SimpleNamespace(
            docstore=SimpleNamespace(
                docs={row.node.node_id: row.node for row in fetched}
            )
        ),
        git_rerank_status=None,
        git_filter=None,
        git_ctx=None,
    )

    def search(query, *, ranking, **kwargs):
        assert kwargs["presentation_floor"] == 0.45
        nodes = (
            retrieval._fuse_candidates(
                [prepared],
                query,
                max_chunks=1,
                allow_lexical_only=True,
            )["wiki"]
            if ranking == "hybrid"
            else fetched
        )
        return {
            "wiki": retrieval._finish(
                prepared,
                nodes,
                query,
                max_docs=1,
                max_chunks=1,
                include_matched_chunks=True,
                include_full_text=False,
                include_all_chunks=False,
                rerank_cfg=CoreV2RerankConfig(enabled=False),
            )
        }

    monkeypatch.setattr(engine, "search", search)
    configs = [SimpleNamespace(name="wiki")]
    case = {"query": "needle", "scope": ["wiki"]}
    freeze = {"max_docs": 1, "raw_threshold": 0}
    raw, trace = run_query(tmp_path, configs, case, "hybrid", freeze, floor=0.45)
    assert [row["node"] for row in trace["before_candidate_clip"]["wiki"]] == [
        "best",
        "middle",
        "low",
    ]
    assert [row["node"] for row in trace["after_candidate_clip"]["wiki"]] == ["best"]
    assert raw["wiki"]["results"][0]["id"] == "best"
    assert trace["dense_retrieved"] is None
    raw, trace = run_query(tmp_path, configs, case, "dense", freeze, floor=0.45)
    assert [row["node"] for row in trace["dense_retrieved"]["wiki"]] == [
        "best",
        "middle",
        "low",
    ]
    assert trace["before_candidate_clip"] is None
    assert trace["after_candidate_clip"] is None
    assert raw["wiki"]["results"][0]["id"] == "best"


def test_persisted_stores_report_is_timing_only_even_with_all_cases():
    from indexed.eval.exact import ARMS, acceptance_status

    report = {
        "cases": 1,
        "expected_cases": 1,
        "missing_models": {},
        "arms": {
            arm: {"failed_cases": [], "queries": [{"id": "test"}]} for arm in ARMS
        },
    }
    assert acceptance_status(report, reused_stores=True) == "timing_only"
    assert acceptance_status(report, reused_stores=False) == "complete"
    report["arms"]["hybrid"]["failed_cases"] = ["test"]
    assert acceptance_status(report, reused_stores=False) == "incomplete"


def test_projection_reports_missing_failed_and_out_of_scope_sources():
    from indexed.eval.exact import project

    case = {
        "id": "test",
        "query": "q",
        "scope": ["missing", "failed", "empty"],
        "relevant": [],
        "distractors": [],
    }
    raw = {
        "failed": {"error": "could not search"},
        "empty": {"results": [], "indexSize": 0},
        "external": {"results": []},
    }
    result = project(case, raw, 0.45)
    assert {row["collection"]: row["status"] for row in result["sources"]} == {
        "missing": "missing",
        "failed": "failed",
        "empty": "empty",
        "external": "ok",
    }
    assert result["raw_scope_violations"] == ["external"]


def test_release_comparison_flags_any_new_negative_and_requires_strict_improvement():
    from indexed.eval.exact import compare_quality

    positive = {
        "id": "p",
        "set": "release",
        "class": "version",
        "query": "q",
        "scope": ["wiki"],
        "distractors": [],
        "relevant": [{"collection": "wiki", "id": "gold"}],
    }
    negative = {**positive, "id": "n", "relevant": []}

    def observation(case, docs):
        row = {
            "id": case["id"],
            "set": case["set"],
            "class": case["class"],
            "floor": 0.45,
            "answerable": bool(case["relevant"]),
            "status": "scored",
            "documents": {"hit_at_1": 1, "hit_at_5": 1, "mrr_at_5": 1},
            "passages": {"hit_at_1": 1, "hit_at_5": 1, "mrr_at_5": 1},
            "ranked_docs": docs,
            "scope_violations": [],
            "distractor_admitted": False,
        }
        return {**case, "results": [row]}

    base = [observation(positive, [["wiki", "gold"]]), observation(negative, [])]
    head = [
        observation(positive, [["wiki", "gold"]]),
        observation(negative, [["wiki", "noise"]]),
    ]
    result = compare_quality([positive, negative], base, head, floor=0.45)
    assert result["pooled"][1]["negative_documents_admitted"] == 1
    head[1]["trace"] = {"before_candidate_clip": {"outside": [{"id": "noise"}]}}
    result = compare_quality([positive, negative], base, head, floor=0.45)
    assert result["scope_violations"] == [{"id": "n", "raw": ["outside"], "public": []}]
    assert result["checks"]["strict_pooled_document_hit_at_1"] is False
    assert result["new_false_positives"] == ["n"]
    assert result["passed"] is False
    with pytest.raises(ValueError, match="order"):
        compare_quality([positive, negative], base, list(reversed(head)), floor=0.45)


def test_release_comparison_flags_out_of_scope_baseline_candidates():
    from indexed.eval.exact import compare_quality

    case = {
        "id": "p",
        "set": "release",
        "class": "issue",
        "query": "q",
        "scope": ["wiki"],
        "distractors": [],
        "relevant": [{"collection": "wiki", "id": "gold"}],
    }
    result = {
        **case,
        "floor": 0.45,
        "answerable": True,
        "status": "scored",
        "documents": {"hit_at_1": 1, "hit_at_5": 1, "mrr_at_5": 1},
        "passages": {"hit_at_1": 1, "hit_at_5": 1, "mrr_at_5": 1},
        "ranked_docs": [["wiki", "gold"]],
        "scope_violations": [],
        "distractor_admitted": False,
    }
    baseline = {
        **case,
        "results": [result],
        "trace": {"before_candidate_clip": {"outside": [{"id": "noise"}]}},
    }
    head = {**case, "results": [result]}
    comparison = compare_quality([case], [baseline], [head], floor=0.45)
    assert comparison["checks"]["zero_scope_violations"] is False
    assert comparison["baseline_scope_violations"] == [
        {"id": "p", "raw": ["outside"], "public": []},
    ]


def test_fixed_inputs_fingerprint_tracks_payload_order_and_model_text():
    from llama_index.core.schema import NodeWithScore, TextNode

    from indexed.eval.exact import fixed_inputs

    rows = [
        NodeWithScore(
            node=TextNode(
                id_="a::chunk_4",
                text="first",
                metadata={"source_id": "a", "model_text": "one"},
            ),
            score=0.4,
        ),
        NodeWithScore(
            node=TextNode(id_="b::chunk_1", text="second", metadata={"source_id": "b"}),
            score=0.5,
        ),
    ]
    first = fixed_inputs("q", ["wiki", "code"], "wiki", rows)
    assert [row["id"] for row in first["candidates"]] == ["a", "b"]
    assert (
        first["sha256"]
        != fixed_inputs("q", ["wiki", "code"], "wiki", rows[::-1])["sha256"]
    )
    assert (
        first["sha256"] != fixed_inputs("q", ["code", "wiki"], "wiki", rows)["sha256"]
    )
    rows[0].node.metadata["model_text"] = "two"
    assert (
        first["sha256"] != fixed_inputs("q", ["wiki", "code"], "wiki", rows)["sha256"]
    )


def test_stage_evidence_distinguishes_clipping_floor_and_ranking():
    from indexed.eval.exact import compare_stages

    case = {"relevant": [{"collection": "wiki", "id": "gold"}]}
    anchor = {"id": "gold", "relevant_passage": True}
    trace = {
        "before_candidate_clip": {"wiki": [anchor]},
        "after_candidate_clip": {"wiki": [anchor]},
        "raw_grouped": {"wiki": [anchor]},
        "floor_surviving": {"wiki": []},
    }
    result = {"documents": {"rank": None}, "passages": {"rank": None}}
    assert compare_stages(case, trace, result)["passages"]["reason"] == "floor"
    trace["after_candidate_clip"]["wiki"] = []
    assert compare_stages(case, trace, result)["passages"]["reason"] == "candidate_clip"
    trace["after_candidate_clip"]["wiki"] = [anchor]
    trace["floor_surviving"]["wiki"] = [anchor]
    result["passages"]["rank"] = 5
    assert compare_stages(case, trace, result)["passages"]["reason"] == "rank"
