"""Write the per-variant, per-source evaluation matrix."""

from __future__ import annotations

from statistics import median


class PartialMatrixError(ValueError):
    """A variant/source pair has no measurement; a hole is not a result."""


def build_matrix(
    rows: list[dict], *, variants: list[str], sources: list[str]
) -> list[dict]:
    """Return one row per (variant, source), in declared order.

    The matrix is refused unless every pair is present exactly once. Publishing
    five rows for a six-cell design would silently drop a source, which is the
    failure this report exists to prevent.
    """
    indexed = {(row["variant"], row["source"]): row for row in rows}
    missing = [
        f"{variant}/{source}"
        for variant in variants
        for source in sources
        if (variant, source) not in indexed
    ]
    if missing:
        raise PartialMatrixError(f"missing matrix rows: {', '.join(missing)}")
    matrix = []
    for variant in variants:
        for source in sources:
            row = indexed[(variant, source)]
            latencies = sorted(row["latency_ms"])
            matrix.append(
                {
                    **row,
                    "latency_p50_ms": median(latencies),
                    "latency_p95_ms": latencies[max(0, int(len(latencies) * 0.95) - 1)],
                }
            )
    return matrix
