"""M2: the ranking default is chosen from a four-variant cross-source benchmark.

Four claims, one test each:

(a) the chosen default (hybrid) is at least as good on MRR as the strongest
    published baseline and stays inside a stated latency budget — if fusion
    does not win, this test fails and the card reports that, instead of
    shipping a default justified by preference;
(b) no variant's top-10 is dominated by one source type — a fusion that buries
    code under issue text has merged nothing;
(c) a fused list never leaves the resolved scope: membership is judged by the
    MCP's own ``require_in_scope`` contract, not re-derived here;
(d) the abstention behaviour of the frozen floor survives the new ranking.

The report-side claim (b) is checked against the committed benchmark report, so
it fails when the numbers regress or the report is missing a cell; the live
claims (a), (c), (d) run the real engine and skip when the pinned model is not
cached, exactly like ``test_mixed_corpus.py``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, cast

import pytest

from tests.conftest import model_available

M2 = Path(__file__).resolve().parents[2] / "eval" / "m2"

#: The variant §"pick the default" selected. Named here so a later change is a
#: one-line change to this constant plus the report that justified it.
DEFAULT_VARIANT = "hybrid"

#: The latency the product will pay for the default: below the rerank
#: baseline's p50 (2489 ms measured on this box, docs/spec/eval/m2-baseline.md),
#: so the default never costs more than the variant it replaces.
HYBRID_P95_BUDGET_MS = 1500.0

#: Frozen with the report: three sources, so an even share is 0.33; a source
#: may be twice its even share before the cross-source order is called biased.
SOURCE_SHARE_CEILING = 0.60


@pytest.fixture(scope="module")
def scope(tmp_path_factory: pytest.TempPathFactory):
    """Build the three-collection scope once, with the real cached model."""
    if not model_available():
        pytest.skip("Embedding model not cached (all-MiniLM-L6-v2)")
    from indexed.eval.mixed import load_golden_set, load_mixed_corpus
    from indexed.eval.mixed_scope import MixedScope

    golden = load_golden_set(M2 / "cases.json")
    corpus = load_mixed_corpus(M2 / "corpus", M2 / "corpus.json")
    collections = tmp_path_factory.mktemp("m2-ranking")
    return MixedScope.build(M2 / "corpus", collections, corpus=corpus, golden=golden)


@pytest.fixture(scope="module")
def golden():
    from indexed.eval.mixed import load_golden_set

    return load_golden_set(M2 / "cases.json")


def _pooled(scope, golden, variant: str) -> dict[str, Any]:
    """MRR, hit@5 and p95 for one variant, from the eval's own scoring."""
    from indexed.eval.mixed import case_observation, percentile

    observations = []
    for case in golden.cases:
        started = time.perf_counter()
        payload = scope.payload(case.query, variant=variant, source=case.source)
        observations.append(
            case_observation(
                case,
                payload,
                variant=variant,
                k=golden.k,
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )
        )
    scored = [cell for cell in observations if cell["scored"]]
    return {
        "mrr": sum(cell["reciprocal_rank"] for cell in scored) / len(scored),
        "hit_rate": sum(1 for cell in scored if cell["hit"]) / len(scored),
        "p95_ms": percentile([cell["elapsed_ms"] for cell in observations], 0.95),
        "leaks": sum(1 for cell in observations if cell["leaked"]),
    }


def test_hybrid_beats_dense_baseline_on_mrr(scope, golden) -> None:
    """(a) The default matches the strongest baseline on MRR, inside a budget."""
    baseline = json.loads((M2 / "report.json").read_text(encoding="utf-8"))
    strongest = max(row["mrr"] for row in baseline["pooled"])

    measured = _pooled(scope, golden, DEFAULT_VARIANT)

    assert measured["mrr"] >= strongest, (
        f"{DEFAULT_VARIANT} MRR {measured['mrr']:.4f} is below the strongest "
        f"published baseline {strongest:.4f}; fusion did not win, so it must "
        f"not be the default"
    )
    assert measured["p95_ms"] <= HYBRID_P95_BUDGET_MS, (
        f"{DEFAULT_VARIANT} p95 {measured['p95_ms']:.0f} ms exceeds the "
        f"{HYBRID_P95_BUDGET_MS:.0f} ms budget"
    )


def test_no_variant_exceeds_source_share_ceiling() -> None:
    """(b) No variant lets one source own the cross-source top-10."""
    from indexed.eval.mixed import VARIANTS, assert_source_shares_within_ceiling

    report_path = M2 / "ranking-report.json"
    assert report_path.is_file(), (
        f"{report_path} is missing: the four-variant benchmark report is the "
        f"only evidence a default may rest on"
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))

    shares = report["attribution"]
    assert {row["variant"] for row in shares} == set(VARIANTS)
    assert {row["source"] for row in shares} == {"issues", "wiki", "code"}
    assert report["policy"]["source_share_ceiling"] == SOURCE_SHARE_CEILING

    assert_source_shares_within_ceiling(shares, ceiling=SOURCE_SHARE_CEILING)

    # The ceiling has to be able to fail: a share above it is refused, so the
    # green above is a measurement and not a check that can never trip.
    from indexed.eval.mixed import SourceBiasError

    biased = [{"variant": "hybrid", "source": "issues", "top10_share": 0.7}]
    with pytest.raises(SourceBiasError, match="hybrid/issues"):
        assert_source_shares_within_ceiling(biased, ceiling=SOURCE_SHARE_CEILING)


def test_fused_results_never_leave_the_scope(scope) -> None:
    """(c) A fused list holds only collections the resolved scope selects."""
    from types import SimpleNamespace

    from indexed.mcp.scope import (
        CollectionOutsideScopeError,
        RequestScope,
        require_in_scope,
    )

    request_scope = cast(
        RequestScope,
        SimpleNamespace(
            selection=SimpleNamespace(
                path=str(M2 / "indexed.toml"), scope=tuple(scope.collections)
            )
        ),
    )
    for name in scope.collections:
        require_in_scope(request_scope, name)
    with pytest.raises(CollectionOutsideScopeError):
        require_in_scope(request_scope, "m2-someone-elses-collection")

    query = (
        "Where is the function that searches several collections and returns "
        "the merged top documents?"
    )
    fused = scope.payload(query, variant=DEFAULT_VARIANT)
    assert fused["documents"], "the fused list is empty; nothing was checked"
    returned = {document["collection"] for document in fused["documents"]}
    assert returned <= set(scope.collections), returned

    # A fused search asked for two of the three collections cannot answer with
    # the third: the scope is the request, not the store.
    narrowed = scope.payload(
        query,
        variant=DEFAULT_VARIANT,
        collections=[scope.collections[0], scope.collections[1]],
    )
    answered = {document["collection"] for document in narrowed["documents"]}
    assert answered <= set(scope.collections[:2]), answered
    assert [source["collection"] for source in narrowed["sources"]] == list(
        scope.collections[:2]
    )


def test_unanswerable_queries_still_abstain_under_fusion(scope, golden) -> None:
    """(d) The frozen floor still abstains on the five negative probes."""
    unanswerable = [case for case in golden.cases if not case.answerable]
    assert len(unanswerable) >= 3

    for case in unanswerable:
        unfiltered = scope.payload(
            case.query,
            variant=DEFAULT_VARIANT,
            source=case.source,
            apply_floor=False,
        )
        top = max(
            (
                hit["relevance"]
                for document in unfiltered["documents"]
                for hit in document["hits"]
            ),
            default=None,
        )
        assert top is None or top < golden.abstention_floor, (
            f"{case.id} produced a top hit at relevance {top:.3f} under "
            f"{DEFAULT_VARIANT}; the frozen floor is {golden.abstention_floor}"
        )

        scoped = scope.payload(case.query, variant=DEFAULT_VARIANT, source=case.source)
        assert scoped["abstained"] is True, case.id
        assert scoped["documents"] == [], case.id
