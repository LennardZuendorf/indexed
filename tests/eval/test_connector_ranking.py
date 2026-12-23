"""Every connector's content is retrievable through the shipped v2 ranking.

Builds the seven mocked sources once through the real connectors and holds the
product engine to the committed ``eval/connectors/report.json``. Skips when the
embedding model is not cached, like the other suites here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.conftest import model_available

ROOT = Path(__file__).resolve().parents[2] / "eval" / "connectors"

#: Same tolerance as the same-job gate: one or two cases of cross-machine drift.
TOLERANCE = 0.04


@pytest.fixture(scope="module")
def measured(tmp_path_factory: pytest.TempPathFactory) -> dict:
    if not model_available():
        pytest.skip("Embedding model not cached (all-MiniLM-L6-v2)")
    from indexed.eval.connector_suite import run_connector_suite

    return run_connector_suite(
        cases_path=ROOT / "cases.json",
        corpus_dir=ROOT / "corpus",
        collections_path=tmp_path_factory.mktemp("connectors"),
        ranking="hybrid",
    )


@pytest.fixture(scope="module")
def committed() -> dict:
    return json.loads((ROOT / "report.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("view", ["scope", "solo"])
@pytest.mark.parametrize("split", ["dev", "holdout"])
def test_quality_holds_on_both_splits(
    measured: dict, committed: dict, view: str, split: str
) -> None:
    now = measured["views"][view]["by_split"][split]
    then = committed["views"][view]["by_split"][split]

    for metric in ("hit@1", "hit@5", "mrr", "answered"):
        assert now[metric] >= then[metric] - TOLERANCE, metric
    assert now["leaked"] <= then["leaked"] + 1


def test_every_source_is_found_in_the_shared_scope(measured: dict) -> None:
    for source, row in measured["views"]["scope"]["by_source"].items():
        assert row["hit@5"] >= 0.8, f"{source}: {row}"


def test_a_warm_query_does_not_reload_the_index(measured: dict) -> None:
    """609 ms p50 before the process-lifetime cache; generous for a busy runner."""
    assert measured["views"]["scope"]["latency_ms"]["p50"] < 250.0
