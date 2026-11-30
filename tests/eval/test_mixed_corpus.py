"""Held-out M2 golden set: three source types, one project scope.

Three claims, one test each:

(a) every golden case resolves to a scoped result list whose documents carry
    ``document_label``, a path or url, and the ``label_source`` that makes the
    label auditable — the same projection CLI and MCP emit;
(b) an unanswerable query is abstained (no document above the frozen
    relevance floor), never answered by a top hit;
(c) the report writer emits exactly one row per (variant x source) and refuses
    a partial matrix instead of publishing a hole as a measurement.

The model-backed claims skip when the pinned embedding model is not cached, so
``pytest tests/eval`` stays offline. ``documents`` in the payload are the hits:
one entry per matched document, each carrying its own matched chunks.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import model_available

M2 = Path(__file__).resolve().parents[2] / "eval" / "m2"

LABEL_SOURCES = {"title", "heading", "text", "path", "id"}


@pytest.fixture(scope="module")
def scope(tmp_path_factory: pytest.TempPathFactory):
    """Build the three-collection scope once, with the real cached model."""
    if not model_available():
        pytest.skip("Embedding model not cached (all-MiniLM-L6-v2)")
    from indexed.eval.mixed import load_golden_set, load_mixed_corpus
    from indexed.eval.mixed_scope import MixedScope

    golden = load_golden_set(M2 / "cases.json")
    corpus = load_mixed_corpus(M2 / "corpus", M2 / "corpus.json")
    collections = tmp_path_factory.mktemp("m2-collections")
    return MixedScope.build(M2 / "corpus", collections, corpus=corpus, golden=golden)


@pytest.fixture(scope="module")
def golden():
    from indexed.eval.mixed import load_golden_set

    return load_golden_set(M2 / "cases.json")


def test_every_golden_case_resolves_to_a_scoped_result_list(scope, golden) -> None:
    """(a) One scope, three declared sources, every document auditable."""
    assert len(golden.cases) >= 24
    assert {case.source for case in golden.cases} == {"issues", "wiki", "code"}
    assert sum(1 for case in golden.cases if case.exact_identifier) >= 4
    assert sum(1 for case in golden.cases if not case.answerable) >= 3

    for case in golden.cases:
        payload = scope.payload(case.query)
        assert payload["schema"] == "indexed.search/1", case.id
        assert [source["collection"] for source in payload["sources"]] == list(
            scope.collections
        ), case.id
        assert {source["status"] for source in payload["sources"]} == {"ok"}, case.id
        assert isinstance(payload["documents"], list), case.id
        for document in payload["documents"]:
            where = f"{case.id}: {document.get('collection')}/{document.get('id')}"
            assert document.get("document_label", "").strip(), where
            assert document.get("label_source") in LABEL_SOURCES, where
            assert document.get("path") or document.get("url"), where
            assert document["hits"], where
            for hit in document["hits"]:
                assert hit["locator"]["kind"], where


def test_unanswerable_cases_never_return_a_top_hit(scope, golden) -> None:
    """(b) A missing answer is abstained, not hallucinated by a near-miss."""
    unanswerable = [case for case in golden.cases if not case.answerable]
    assert len(unanswerable) >= 3

    for case in unanswerable:
        unfiltered = scope.payload(case.query, source=case.source, apply_floor=False)
        top = max(
            (
                hit["relevance"]
                for document in unfiltered["documents"]
                for hit in document["hits"]
            ),
            default=None,
        )
        assert top is None or top < golden.abstention_floor, (
            f"{case.id} produced a top hit at relevance {top:.3f}; the frozen "
            f"abstention floor is {golden.abstention_floor}"
        )

        scoped = scope.payload(case.query, source=case.source)
        assert scoped["abstained"] is True, case.id
        assert scoped["documents"] == [], case.id


def _observations(missing: tuple[str, str] | None = None) -> list[dict]:
    """One scored observation per (variant, source, case), minus one pair to drop."""
    rows: list[dict] = []
    from indexed.eval.mixed import VARIANTS

    for variant in VARIANTS:
        for source in ("issues", "wiki", "code"):
            if (variant, source) == missing:
                continue
            for index, (rank, leaked) in enumerate(((1, False), (2, False), (5, True))):
                rows.append(
                    {
                        "variant": variant,
                        "source": source,
                        "case_id": f"{variant}-{source}-{index}",
                        "elapsed_ms": 10.0 * (index + 1),
                        "scored": not leaked,
                        "hit": not leaked,
                        "reciprocal_rank": 0.0 if leaked else 1.0 / rank,
                        "leaked": leaked,
                    }
                )
    return rows


def test_report_writer_emits_one_row_per_variant_and_source() -> None:
    """(c) The matrix is complete or it is refused — never partly published."""
    from indexed.eval.mixed import VARIANTS, build_matrix

    rows = build_matrix(_observations())

    assert len(rows) == len(VARIANTS) * 3
    assert [(row["variant"], row["source"]) for row in rows] == [
        (variant, source)
        for variant in VARIANTS
        for source in ("issues", "wiki", "code")
    ]
    for row in rows:
        assert row["cases"] == 3
        assert row["hit_rate"] == pytest.approx(1.0)
        assert row["mrr"] == pytest.approx((1.0 + 0.5) / 2.0)
        assert row["unanswerable_leaks"] == 1
        assert row["latency_p50_ms"] == pytest.approx(20.0)
        assert row["latency_p95_ms"] >= row["latency_p50_ms"]

    from indexed.eval.mixed import PartialMatrixError

    with pytest.raises(PartialMatrixError, match=r"dense\+rerank/code"):
        build_matrix(_observations(missing=("dense+rerank", "code")))
