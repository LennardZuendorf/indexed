#!/usr/bin/env python
"""Measure v2 retrieval over every connector type, with the APIs mocked.

Builds seven throwaway v2 collections from ``eval/connectors/corpus`` through
the real connectors and asks the judged cases. Needs the default embedding model
in the local HuggingFace cache and nothing else:

    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \\
      uv run python scripts/measure_connectors.py --out /tmp/connectors.json

``--write-baseline`` replaces ``eval/connectors/report.json``: the deliberate,
reviewed step that goes with a retrieval change.
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from indexed.eval.cases import write_json
from indexed.eval.connector_suite import run_connector_suite

ROOT = Path("eval/connectors")


def _line(label: str, row: dict) -> str:
    hit_k = next(key for key in row if key.startswith("hit@") and key != "hit@1")
    return (
        f"  {label:<16} hit@1 {row['hit@1'] or 0:.3f}  {hit_k} {row[hit_k] or 0:.3f}  "
        f"MRR {row['mrr'] or 0:.3f}  answered {row['answered'] or 0:.3f}  "
        f"leaked {row['leaked']}/{row['unanswerable']}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=ROOT / "cases.json")
    parser.add_argument("--corpus", type=Path, default=ROOT / "corpus")
    parser.add_argument("--ranking", choices=("dense", "hybrid"), default="hybrid")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="indexed-connectors-") as owned:
        report = run_connector_suite(
            cases_path=args.cases,
            corpus_dir=args.corpus,
            collections_path=Path(owned),
            ranking=args.ranking,
        )
    for view, block in report["views"].items():
        latency = block["latency_ms"]
        print(f"{view}  p50 {latency['p50']:.1f} ms  p95 {latency['p95']:.1f} ms")
        print(_line("pooled", block["pooled"]))
        for axis in ("by_split", "by_source", "by_kind"):
            for name, row in block[axis].items():
                print(_line(name, row))
    for path in (args.out, ROOT / "report.json" if args.write_baseline else None):
        if path is not None:
            write_json(path, report)
            print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
