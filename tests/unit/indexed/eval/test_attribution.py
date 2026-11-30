"""Unit tests for the M2 attribution matrix and its source-share ceiling (#205)."""

from __future__ import annotations

import pytest

from indexed.eval.mixed import (
    SOURCE_SHARE_CEILING,
    PartialMatrixError,
    SourceBiasError,
    assert_source_shares_within_ceiling,
    attribution_shares,
)


def _observation(variant: str, top_sources: list[str]) -> dict:
    return {"variant": variant, "top_sources": top_sources}


def test_attribution_shares_are_the_mean_of_each_cases_top_window() -> None:
    """The share is over the cross-source list a user sees, per case, averaged."""
    observations = [
        _observation(
            "hybrid", ["m2-issues", "m2-issues", "m2-wiki", "m2-code", "m2-wiki"]
        ),
        _observation("hybrid", ["m2-code", "m2-code", "m2-code", "m2-code", "m2-wiki"]),
    ]
    rows = attribution_shares(observations, top=5, variants=("hybrid",))

    shares = {(row["variant"], row["source"]): row for row in rows}
    assert shares[("hybrid", "issues")]["top10_share"] == pytest.approx(0.2)
    assert shares[("hybrid", "wiki")]["top10_share"] == pytest.approx(0.3)
    assert shares[("hybrid", "code")]["top10_share"] == pytest.approx(0.5)
    # The worst single case is kept visible beside the mean: a 0.5 average can
    # hide one case where a source owned everything.
    assert shares[("hybrid", "code")]["max_case_share"] == pytest.approx(0.8)


def test_attribution_shares_refuse_a_hole_in_the_matrix() -> None:
    with pytest.raises(PartialMatrixError, match="hybrid/rerank"):
        attribution_shares(
            [_observation("hybrid", ["m2-issues"])],
            variants=("hybrid", "hybrid/rerank"),
        )


def test_source_share_ceiling_refuses_one_source_owning_the_order() -> None:
    assert_source_shares_within_ceiling(
        [{"variant": "hybrid", "source": "code", "top10_share": SOURCE_SHARE_CEILING}]
    )
    with pytest.raises(SourceBiasError, match="hybrid/code"):
        assert_source_shares_within_ceiling(
            [
                {
                    "variant": "hybrid",
                    "source": "code",
                    "top10_share": SOURCE_SHARE_CEILING + 0.01,
                }
            ]
        )
