#!/usr/bin/env python
"""Measure the four M2 ranking variants (the deliberate regeneration step).

This is the reviewed way to regenerate ``docs/spec/eval/m2-ranking.md`` and
``eval/m2/ranking-report.json``. It calls the real engine with the real
embedding model and reranker from the local HuggingFace cache; it never calls
GitHub. Provision the two models once, then run offline:

    uv run python -c 'from huggingface_hub import snapshot_download; snapshot_download("sentence-transformers/all-MiniLM-L6-v2"); snapshot_download("cross-encoder/ms-marco-MiniLM-L-6-v2")'
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run python scripts/measure_m2_ranking.py

The report refuses to be written when one source type owns more than the stated
ceiling of the cross-source top-10, and the four-variant matrix must be complete
— a hole is not a measurement.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from indexed.eval.cases import write_json
from indexed.eval.mixed_run import run_m2_eval

DEFAULT_CASES = Path("eval/m2/cases.json")
DEFAULT_CORPUS = Path("eval/m2/corpus")
DEFAULT_MANIFEST = Path("eval/m2/corpus.json")
DEFAULT_OUT = Path("eval/m2/ranking-report.json")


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
    )
    write_json(args.out, report)
    print(
        json.dumps(
            {
                "out": str(args.out),
                "pooled": report["pooled"],
                "attribution": report["attribution"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
