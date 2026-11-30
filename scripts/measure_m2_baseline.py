#!/usr/bin/env python
"""Measure the M2 mixed-corpus baseline (dense and dense+rerank).

This is the deliberate, reviewed regeneration step for
``docs/spec/eval/m2-baseline.md``. It calls the real engine with the real
embedding model and reranker from the local HuggingFace cache; it never calls
GitHub. Provision the models first, then run offline:

    uv run python scripts/measure_m2_baseline.py --out eval/m2/report.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from indexed.eval.cases import write_json
from indexed.eval.mixed import BASELINE_VARIANTS
from indexed.eval.mixed_run import run_m2_eval

DEFAULT_CASES = Path("eval/m2/cases.json")
DEFAULT_CORPUS = Path("eval/m2/corpus")
DEFAULT_MANIFEST = Path("eval/m2/corpus.json")
DEFAULT_OUT = Path("eval/m2/report.json")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--corpus-manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    report = run_m2_eval(
        cases_path=args.cases,
        corpus_dir=args.corpus,
        corpus_manifest=args.corpus_manifest,
        variants=BASELINE_VARIANTS,
    )
    write_json(args.out, report)
    print(json.dumps({"out": str(args.out), "matrix": report["matrix"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
