"""Measure the M2 golden set for the retrieval variants that exist today.

Dense and dense+rerank are measured over the same frozen cases, corpus and
abstention policy. Every case is scored against its own source's slice of the
scoped result list (attribution), so a source cannot borrow another source's
hit; the per-source rows and the pooled row are computed from the same saved
observations, which is what makes the report recomputable.
"""

from __future__ import annotations

import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from indexed.eval.mixed import (
    SOURCE_SHARE_CEILING,
    VARIANTS,
    GoldenCase,
    GoldenSet,
    MixedCorpus,
    attribution_shares,
    assert_source_shares_within_ceiling,
    build_matrix,
    case_observation,
    load_golden_set,
    load_mixed_corpus,
    percentile,
)
from indexed.eval.mixed_scope import MixedScope

REPORT_SCHEMA = "indexed.eval.m2-report.v1"


def _case_observation(
    case: GoldenCase,
    payload: Dict[str, Any],
    *,
    variant: str,
    k: int,
    elapsed_ms: float,
    top_sources: Sequence[str] = (),
) -> Dict[str, Any]:
    """One case's scored evidence plus the cross-source order it produced."""
    observation = case_observation(
        case, payload, variant=variant, k=k, elapsed_ms=elapsed_ms
    )
    observation["top_sources"] = list(top_sources)
    return observation


def run_m2_eval(
    *,
    cases_path: Path,
    corpus_dir: Path,
    corpus_manifest: Path,
    collections_path: Optional[Path] = None,
    variants: Sequence[str] = VARIANTS,
    scope: Optional[MixedScope] = None,
) -> Dict[str, Any]:
    """Build the scope (unless given), run every variant, return the report."""
    golden: GoldenSet = load_golden_set(cases_path)
    corpus: MixedCorpus = load_mixed_corpus(corpus_dir, corpus_manifest)

    owned: Optional[tempfile.TemporaryDirectory] = None
    if scope is None:
        if collections_path is None:
            owned = tempfile.TemporaryDirectory(prefix="indexed-m2-")
            collections_path = Path(owned.name)
        scope = MixedScope.build(
            corpus_dir, Path(collections_path), corpus=corpus, golden=golden
        )

    observations: List[Dict[str, Any]] = []
    try:
        for variant in variants:
            for case in golden.cases:
                started = time.perf_counter()
                payload, top_sources = scope.observe(
                    case.query, variant=variant, source=case.source
                )
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                observation = _case_observation(
                    case,
                    payload,
                    variant=variant,
                    k=golden.k,
                    elapsed_ms=elapsed_ms,
                    top_sources=top_sources,
                )
                if not observation["sources_ok"]:
                    raise RuntimeError(
                        f"{case.id}: a scoped source did not answer: "
                        f"{scope.retrieval_errors}"
                    )
                observations.append(observation)
    finally:
        if owned is not None:
            owned.cleanup()

    matrix = build_matrix(observations, variants=variants)
    pooled = _pooled_rows(observations, variants)
    attribution = attribution_shares(observations, variants=variants)
    # A report whose top-10 is owned by one source type is not a cross-source
    # result: refuse to publish it rather than footnote it.
    assert_source_shares_within_ceiling(attribution)
    return {
        "schema": REPORT_SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "corpus": {
            "corpus_id": corpus.corpus_id,
            "tree_sha256": corpus.tree_sha256,
            "files": len(corpus.files),
        },
        "case_set": {
            "path": str(cases_path),
            "sha256": golden.sha256,
            "cases": len(golden.cases),
            "answerable": sum(1 for case in golden.cases if case.answerable),
            "unanswerable": sum(1 for case in golden.cases if not case.answerable),
            "exact_identifier": sum(
                1 for case in golden.cases if case.exact_identifier
            ),
        },
        "policy": {
            "k": golden.k,
            "abstention_floor": golden.abstention_floor,
            "max_docs": 10,
            "source_share_ceiling": SOURCE_SHARE_CEILING,
            "variants": {
                "dense": "engine 2, cosine, rerank off",
                "dense+rerank": "engine 2, cosine candidates, cross-encoder rescore",
                "hybrid": "engine 2, cosine + BM25 fused (one cross-source order)",
                "hybrid+rerank": "engine 2, fused candidates, cross-encoder rescore",
            },
        },
        "environment": _environment(),
        "matrix": matrix,
        "pooled": pooled,
        "attribution": attribution,
        "cases": observations,
    }


def _pooled_rows(
    observations: Sequence[Dict[str, Any]], variants: Sequence[str]
) -> List[Dict[str, Any]]:
    """One row per variant over all sources, from the same observations."""
    rows: List[Dict[str, Any]] = []
    for variant in variants:
        cells = [cell for cell in observations if cell["variant"] == variant]
        scored = [cell for cell in cells if cell["scored"]]
        latencies = sorted(cell["elapsed_ms"] for cell in cells)
        leaks = sum(1 for cell in cells if cell["leaked"])
        rows.append(
            {
                "variant": variant,
                "cases": len(cells),
                "answerable": len(scored),
                "hit_rate": (
                    sum(1 for cell in scored if cell["hit"]) / len(scored)
                    if scored
                    else None
                ),
                "mrr": (
                    sum(cell["reciprocal_rank"] for cell in scored) / len(scored)
                    if scored
                    else None
                ),
                "unanswerable_leaks": leaks,
                "latency_p50_ms": round(percentile(latencies, 0.5), 3),
                "latency_p95_ms": round(percentile(latencies, 0.95), 3),
            }
        )
    return rows


def _environment() -> Dict[str, Any]:
    """Provenance from the existing eval runner, not a second dialect."""
    from indexed.eval.runner import _environment as runner_environment

    environment = runner_environment()
    environment.pop("converter_inputs", None)
    return environment


__all__ = ["REPORT_SCHEMA", "run_m2_eval"]
