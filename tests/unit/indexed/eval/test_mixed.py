"""Unit contract for the M2 artifacts and the report matrix (no model)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from indexed.eval.mixed import (
    MixedDataError,
    PartialMatrixError,
    build_matrix,
    document_key,
    load_golden_set,
    load_mixed_corpus,
    percentile,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
M2 = REPO_ROOT / "eval" / "m2"

SOURCE_TYPES = ("issues", "wiki", "code")


def _case(index: int, **overrides) -> dict:
    case = {
        "id": f"case-{index}",
        "query": f"query {index}",
        "source": SOURCE_TYPES[index % 3],
        "relevant": [f"issue-{index}"],
        "distractors": [],
        "provenance": "unit test",
        "rationale": "unit test",
    }
    case.update(overrides)
    return case


def _write_cases(path: Path, cases: list[dict], **overrides) -> Path:
    payload = {
        "schema": "indexed.eval.mixed-cases.v1",
        "corpus_id": "unit",
        "k": 5,
        "abstention_floor": 0.6,
        "cases": cases,
        **overrides,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _observations(missing: tuple[str, str] | None = None) -> list[dict]:
    rows = []
    from indexed.eval.mixed import VARIANTS

    for variant in VARIANTS:
        for source in SOURCE_TYPES:
            if (variant, source) == missing:
                continue
            rows.append(
                {
                    "variant": variant,
                    "source": source,
                    "case_id": "one",
                    "elapsed_ms": 10.0,
                    "scored": True,
                    "hit": True,
                    "reciprocal_rank": 1.0,
                    "leaked": False,
                }
            )
    return rows


def test_pinned_corpus_matches_its_manifest() -> None:
    """The committed corpus and the committed hashes are the same bytes."""
    corpus = load_mixed_corpus(M2 / "corpus", M2 / "corpus.json")
    assert corpus.corpus_id == "m2-mixed-project"
    assert len(corpus.files) == 24
    assert {entry["source_type"] for entry in corpus.files} == set(SOURCE_TYPES)
    assert len({entry["doc_id"] for entry in corpus.files}) == 24


def test_corpus_drift_is_refused(tmp_path: Path) -> None:
    """A changed byte cannot pass as the corpus a report claimed to measure."""
    manifest = json.loads((M2 / "corpus.json").read_text(encoding="utf-8"))
    corpus_dir = tmp_path / "corpus"
    for entry in manifest["files"]:
        target = corpus_dir / entry["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((M2 / "corpus" / entry["path"]).read_bytes())
    (corpus_dir / "wiki" / "guides" / "install.md").write_text("tampered\n")
    with pytest.raises(MixedDataError, match="drift"):
        load_mixed_corpus(corpus_dir, M2 / "corpus.json")


def test_golden_set_requires_twenty_four_cases(tmp_path: Path) -> None:
    path = _write_cases(tmp_path / "cases.json", [_case(index) for index in range(23)])
    with pytest.raises(MixedDataError, match=">= 24"):
        load_golden_set(path)


def test_golden_set_refuses_duplicate_ids(tmp_path: Path) -> None:
    cases = [_case(index) for index in range(24)]
    cases[1]["id"] = cases[0]["id"]
    path = _write_cases(tmp_path / "cases.json", cases)
    with pytest.raises(MixedDataError, match="duplicate"):
        load_golden_set(path)


def test_golden_set_requires_an_abstention_floor(tmp_path: Path) -> None:
    path = _write_cases(tmp_path / "cases.json", [_case(0)])
    data = json.loads(path.read_text())
    data.pop("abstention_floor")
    path.write_text(json.dumps(data))
    with pytest.raises(MixedDataError, match="abstention_floor"):
        load_golden_set(path)


def test_document_keys_are_source_relative() -> None:
    assert document_key("m2-issues", "acme/orbit#142") == "acme/orbit#142"
    assert (
        document_key("m2-wiki", "runbooks/reindex-a-collection.md")
        == "wiki/runbooks/reindex-a-collection.md"
    )
    assert (
        document_key("m2-code", "/repo/eval/m2/corpus/code/orbit/search.py")
        == "code/orbit/search.py"
    )


def test_percentile_is_nearest_rank() -> None:
    assert percentile([10.0, 20.0, 30.0], 0.5) == 20.0
    assert percentile([10.0, 20.0, 30.0], 0.95) == 30.0
    assert percentile([7.0], 0.95) == 7.0


def test_matrix_has_one_row_per_variant_and_source() -> None:
    from indexed.eval.mixed import VARIANTS

    rows = build_matrix(_observations())
    assert [(row["variant"], row["source"]) for row in rows] == [
        (variant, source) for variant in VARIANTS for source in SOURCE_TYPES
    ]


@pytest.mark.parametrize("missing", [("dense", "issues"), ("dense+rerank", "code")])
def test_matrix_refuses_a_missing_cell(missing: tuple[str, str]) -> None:
    with pytest.raises(PartialMatrixError, match="/".join(missing).replace("+", r"\+")):
        build_matrix(_observations(missing=missing))


def test_matrix_refuses_an_unknown_cell() -> None:
    rows = _observations() + [
        {
            "variant": "hybrid+bogus",
            "source": "issues",
            "elapsed_ms": 1.0,
            "scored": True,
            "hit": True,
            "reciprocal_rank": 1.0,
            "leaked": False,
        }
    ]
    with pytest.raises(PartialMatrixError, match="unexpected"):
        build_matrix(rows)
