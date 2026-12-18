#!/usr/bin/env python
"""Check the frozen #463 release quality gates against ordered counterparts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from indexed.eval.exact import compare_quality, load_fixture

SENTINELS = ("V1", "I1", "E1", "S1")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--head", type=Path, required=True)
    parser.add_argument("--sentinels", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, default=Path("eval/exact"))
    args = parser.parse_args()
    freeze, cases, _ = load_fixture(args.fixture)
    release = [case for case in cases if case["set"] == "release"]
    scope = {name for case in release for name in case["scope"]}
    documents = [doc for doc in freeze["documents"] if doc["collection"] in scope]
    baseline, head, smoke = [
        json.loads(path.read_bytes()) for path in (args.base, args.head, args.sentinels)
    ]
    if not baseline["environment"]["indexed_git_rev"].startswith(freeze["baseline"]):
        parser.error("baseline revision differs from the frozen baseline")
    for report in (baseline, head, smoke):
        if report["missing_models"]:
            parser.error("measured report has missing models")
        for key in ("models", "floor", "floor_control", "raw_threshold", "max_docs"):
            if report["freeze"][key] != freeze[key]:
                parser.error(f"measured fixture changes {key}")
    for report in (baseline, head):
        if [
            doc for doc in report["freeze"]["documents"] if doc["collection"] in scope
        ] != documents:
            parser.error("release source identities, digests or order differ")
    if smoke["freeze"]["cases_sha256"] != freeze["cases_sha256"]:
        parser.error("rank sentinels must use the current freeze")
    if smoke["freeze"]["documents"] != freeze["documents"]:
        parser.error("sentinel sources differ")
    if (
        baseline["environment"]["numerical_dependencies"]
        != head["environment"]["numerical_dependencies"]
    ):
        parser.error("baseline and head numerical dependencies differ")

    before, after = [
        [
            row
            for row in report["arms"]["hybrid"]["queries"]
            if any(result["set"] == "release" for result in row["results"])
        ]
        for report in (baseline, head)
    ]
    floor = freeze["floor"]
    comparison = compare_quality(release, before, after, floor=floor)
    control = compare_quality(release, before, after, floor=freeze["floor_control"])

    sentinels = {}
    fixtures = {case["id"]: case for case in cases}
    for row in smoke["arms"]["hybrid"]["queries"]:
        key = row["id"]
        if key not in SENTINELS:
            continue
        fixture = fixtures[key]
        if key in sentinels or any(
            row[field] != fixture[field]
            for field in ("query", "scope", "relevant", "distractors")
        ):
            parser.error(f"sentinel identity differs for {key}")
        results = [r for r in row["results"] if r["floor"] == floor]
        if len(results) != 1:
            parser.error(f"missing unique product floor for {key}")
        result = results[0]
        sentinels[key] = {
            "document_rank": result["documents"]["rank"],
            "passage_rank": result["passages"]["rank"],
            "passed": (
                result["documents"]["rank"] == result["passages"]["rank"] == 1
                and all(source["status"] == "ok" for source in result["sources"])
                and not (
                    result["scope_violations"] or result.get("raw_scope_violations")
                )
            ),
        }
    if set(sentinels) != set(SENTINELS):
        parser.error("all four rank sentinels are required")
    comparison["checks"]["all_rank_sentinels"] = all(
        row["passed"] for row in sentinels.values()
    )
    comparison["passed"] = all(comparison["checks"].values())
    output = {
        "product_floor": comparison,
        "floor_zero_diagnostic": control,
        "sentinels": sentinels,
    }
    args.out.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    if not comparison["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
