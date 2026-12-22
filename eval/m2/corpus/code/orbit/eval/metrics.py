"""Retrieval metrics for the evaluation report."""

from __future__ import annotations

from typing import Sequence


def hit_rate(
    rankings: Sequence[Sequence[str]], relevant: Sequence[Sequence[str]], k: int
) -> float:
    """Fraction of queries with a relevant document in the first ``k``."""
    if not rankings:
        return 0.0
    hits = 0
    for ranked, wanted in zip(rankings, relevant):
        if set(ranked[:k]) & set(wanted):
            hits += 1
    return hits / len(rankings)


def reciprocal_rank(ranked: Sequence[str], relevant: Sequence[str]) -> float:
    """1 / rank of the first relevant document, or 0.0 when it is absent."""
    wanted = set(relevant)
    for rank, document_id in enumerate(ranked, start=1):
        if document_id in wanted:
            return 1.0 / rank
    return 0.0
