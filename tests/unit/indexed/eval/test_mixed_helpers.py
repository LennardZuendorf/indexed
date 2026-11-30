"""Unit coverage for the M2 harness seams that need no model.

The heavy path (``MixedScope.build`` → engine → embedder) is exercised by
``tests/eval/test_mixed_corpus.py`` with the real cached model. These tests cover
the pieces that decide *what the report means* — aggregation, provenance, and the
recorded-fixture adapter — so a regression there fails without a 65-second model
build, and so the patch gate can see the harness's own code.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from indexed.eval.mixed_run import _pooled_rows
from indexed.eval.mixed_scope import (
    _best_relevance,
    _FixtureReader,
    _issue_document,
)

M2 = Path(__file__).resolve().parents[4] / "eval" / "m2"


def _observation(variant: str, *, hit: bool, rr: float, ms: float, leaked: bool = False):
    return {
        "variant": variant,
        "source": "code",
        "case_id": "c",
        "elapsed_ms": ms,
        "scored": True,
        "hit": hit,
        "reciprocal_rank": rr,
        "leaked": leaked,
    }


def test_pooled_rows_aggregate_hit_rate_mrr_and_latency() -> None:
    observations = [
        _observation("dense", hit=True, rr=1.0, ms=10.0),
        _observation("dense", hit=False, rr=0.0, ms=20.0),
        _observation("dense", hit=True, rr=0.5, ms=30.0),
        _observation("dense+rerank", hit=True, rr=1.0, ms=100.0, leaked=True),
    ]

    rows = _pooled_rows(observations, ["dense", "dense+rerank"])

    assert [row["variant"] for row in rows] == ["dense", "dense+rerank"]
    dense = rows[0]
    assert dense["cases"] == 3
    assert dense["answerable"] == 3
    assert dense["hit_rate"] == pytest.approx(2 / 3)
    assert dense["mrr"] == pytest.approx((1.0 + 0.0 + 0.5) / 3)
    assert dense["unanswerable_leaks"] == 0
    assert dense["latency_p50_ms"] == pytest.approx(20.0)
    assert dense["latency_p95_ms"] >= dense["latency_p50_ms"]

    rerank = rows[1]
    assert rerank["unanswerable_leaks"] == 1, "a leak must survive into the pooled row"


def test_pooled_rows_leave_an_unanswered_variant_empty_not_zero() -> None:
    """No scored case is `None`, not 0.0 — zero would read as a measured miss."""
    unscored = dict(
        _observation("dense", hit=False, rr=0.0, ms=5.0), scored=False
    )

    rows = _pooled_rows([unscored], ["dense"])

    assert rows[0]["cases"] == 1
    assert rows[0]["answerable"] == 0
    assert rows[0]["hit_rate"] is None
    assert rows[0]["mrr"] is None


def test_pooled_rows_refuse_an_empty_measurement() -> None:
    """No observations at all is not a zero score, it is no measurement."""
    with pytest.raises(Exception, match="percentile|empty|no latenc"):
        _pooled_rows([], ["dense"])


def test_environment_provenance_drops_converter_inputs() -> None:
    from indexed.eval.mixed_run import _environment

    environment = _environment()

    assert isinstance(environment, dict) and environment
    assert "converter_inputs" not in environment


def test_recorded_issue_fixture_becomes_converter_input() -> None:
    raw = json.loads(sorted((M2 / "corpus" / "issues").glob("*.json"))[0].read_text())

    document = _issue_document(raw)

    assert document["id"] == f"acme/orbit#{raw['number']}"
    assert document["url"] == raw["html_url"]
    assert document["kind"] == "issue"
    assert document["state"] == str(raw["state"]).upper()
    assert isinstance(document["comments"], list)
    for comment in document["comments"]:
        assert comment["id"] and comment["url"]


def test_fixture_reader_reads_recorded_issues_and_declares_github() -> None:
    paths = sorted((M2 / "corpus" / "issues").glob("*.json"))
    reader = _FixtureReader(paths)

    assert reader.get_number_of_documents() == len(paths)
    documents = list(reader.read_all_documents())
    assert len(documents) == len(paths)
    assert all(document["kind"] == "issue" for document in documents)
    assert reader.get_reader_details()["type"] == "github"


def test_best_relevance_is_the_document_maximum_and_zero_when_unscored() -> None:
    assert (
        _best_relevance({"hits": [{"relevance": 0.2}, {"relevance": 0.7}]}) == 0.7
    )
    assert _best_relevance({"hits": []}) == 0.0
    assert _best_relevance({}) == 0.0
