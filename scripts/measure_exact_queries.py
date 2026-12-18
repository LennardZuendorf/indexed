#!/usr/bin/env python
"""Replay the frozen exact-query study with pinned offline models."""

from __future__ import annotations

import argparse
import json
from math import ceil
import os
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from time import perf_counter

from indexed.eval.exact import (
    ARMS,
    Record,
    acceptance_status,
    aggregate,
    build_indexes,
    load_fixture,
    project,
    run_query,
)
from indexed.eval.runner import RunConfig
from indexed.eval.runtime_config import evaluation_config, source_environment
from indexed.protocols.models import SourceConfig


def available(model: dict[str, str], hub: Path) -> bool:
    cache = hub / ("models--" + model["id"].replace("/", "--"))
    revision = model["revision"]
    ref = cache / "refs" / "main"
    return (
        ref.is_file()
        and ref.read_text().strip() == revision
        and any(
            (cache / "snapshots" / revision / name).is_file()
            for name in ("model.safetensors", "pytorch_model.bin", "onnx/model.onnx")
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, default=Path("eval/exact"))
    parser.add_argument("--arm", action="append", choices=ARMS)
    parser.add_argument(
        "--case", action="append", help="Limit to specific frozen case IDs."
    )
    parser.add_argument(
        "--study", action="append", choices=("smoke", "release", "control")
    )
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument(
        "--prepare-stores",
        type=Path,
        help="Build selected fixtures in a new scratch directory and exit.",
    )
    storage.add_argument(
        "--stores",
        type=Path,
        help="Reuse persisted isolated fixture stores without building.",
    )
    parser.add_argument("--warm-repeats", type=int, default=2)
    parser.add_argument(
        "--fixed-replay",
        action="store_true",
        help="Measure the same clipped MiniLM inputs with and without protection.",
    )
    args = parser.parse_args()
    if args.warm_repeats < 0:
        parser.error("--warm-repeats must be nonnegative")
    if (
        os.environ.get("HF_HUB_OFFLINE") != "1"
        or os.environ.get("TRANSFORMERS_OFFLINE") != "1"
    ):
        parser.error("set HF_HUB_OFFLINE=1 and TRANSFORMERS_OFFLINE=1")
    if not os.environ.get("HF_HOME"):
        parser.error("set HF_HOME to an isolated cache with the pinned snapshots")

    freeze, cases, _ = load_fixture(args.fixture)
    total_cases = len(cases)
    if args.study:
        cases = [case for case in cases if case["set"] in args.study]
    if args.case:
        cases = [case for case in cases if case["id"] in args.case]
        if len(cases) != len(set(args.case)):
            parser.error("unknown --case")
    if not cases:
        parser.error("no frozen cases select this study")
    names = {name for case in cases for name in case["scope"]}
    hub = Path(os.environ["HF_HOME"]) / "hub"
    missing = {
        key: value
        for key, value in freeze["models"].items()
        if not available(value, hub)
    }
    report: Record = {
        "schema": "indexed-exact-ranking-report-v2",
        "environment": {**source_environment(), "platform": platform.platform()},
        "freeze": freeze,
        "cases": len(cases),
        "missing_models": missing,
        "valid_for_acceptance": False,
        "status": "timing_only" if args.stores else "incomplete",
        "expected_arms": list(ARMS),
        "expected_cases": total_cases,
        "case_selection": [case["id"] for case in cases],
        "arms": {},
    }

    def save() -> None:
        args.out.write_text(
            json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8"
        )

    save()
    config = RunConfig(
        embedding_model=freeze["models"]["embedding"]["id"],
        reranker_model=freeze["models"]["reranker"]["id"],
        score_threshold=freeze["raw_threshold"],
        max_docs=freeze["max_docs"],
    )
    with (
        TemporaryDirectory(prefix="indexed-463-exact-") as work,
        evaluation_config(config),
    ):
        if "embedding" not in missing:
            destination = (
                args.stores or args.prepare_stores or Path(work) / "collections"
            ).resolve()
            if args.stores:
                if any(
                    not (destination / name / "manifest.json").is_file()
                    for name in names
                ):
                    parser.error("missing fixture stores for the requested case scopes")
                configs = [
                    SourceConfig(name=name, type="localFiles", base_url_or_path="")
                    for name in sorted(names)
                ]
            else:
                if args.prepare_stores:
                    destination.mkdir(parents=True, exist_ok=False)
                start = perf_counter()
                configs, evidence = build_indexes(
                    args.fixture.resolve(),
                    destination,
                    {
                        **freeze,
                        "documents": [
                            row
                            for row in freeze["documents"]
                            if row["collection"] in names
                        ],
                    },
                )
                report["build"] = evidence
                report["build_ms"] = (perf_counter() - start) * 1000
                if args.prepare_stores:
                    report["status"] = "stores_prepared"
                    save()
                    return
            for arm in args.arm or ARMS:
                if arm == "hybrid_minilm" and "reranker" in missing:
                    continue
                observations: list[Record] = []
                samples: list[float] = []
                warm_failures = []
                floors = (
                    [0] if arm == "bm25" else [freeze["floor"], freeze["floor_control"]]
                )
                for repeat in range(args.warm_repeats + 1):
                    for case in cases:
                        raw, trace = run_query(
                            destination,
                            configs,
                            case,
                            arm,
                            freeze,
                            floor=floors[0],
                            fixed_replay=args.fixed_replay
                            and arm == "hybrid_minilm"
                            and repeat == 0,
                        )
                        samples.append(trace["elapsed_ms_with_observation"])
                        if repeat:
                            if any(entry.get("error") for entry in raw.values()):
                                warm_failures.append(case["id"])
                            continue
                        results = [project(case, raw, floors[0], trace=trace)]
                        traces = {str(floors[0]): trace}
                        for floor in floors[1:]:
                            control, control_trace = run_query(
                                destination,
                                configs,
                                case,
                                arm,
                                freeze,
                                floor=floor,
                                fixed_replay=args.fixed_replay
                                and arm == "hybrid_minilm",
                            )
                            results.append(
                                project(case, control, floor, trace=control_trace)
                            )
                            traces[str(floor)] = control_trace
                        observations.append(
                            {
                                "id": case["id"],
                                "query": case["query"],
                                "scope": case["scope"],
                                "relevant": case["relevant"],
                                "distractors": case["distractors"],
                                "trace": trace,
                                "traces_by_floor": traces,
                                "results": results,
                            }
                        )
                warm = sorted(samples[len(cases) :])
                n = len(cases)
                rounds = [sorted(samples[i : i + n]) for i in range(n, len(samples), n)]
                results = [row for obs in observations for row in obs["results"]]
                summaries = {}
                for floor in sorted({row["floor"] for row in results}):
                    for study in sorted({row["set"] for row in results}):
                        subset = [
                            row
                            for row in results
                            if row["floor"] == floor and row["set"] == study
                        ]
                        summaries[f"{study}/{floor}"] = {
                            "pooled": aggregate(subset),
                            "classes": {
                                kind: aggregate(
                                    [row for row in subset if row["class"] == kind]
                                )
                                for kind in sorted({row["class"] for row in subset})
                            },
                        }
                report["arms"][arm] = {
                    "floor_policy": "order_only"
                    if arm == "bm25"
                    else "public_relevance",
                    "timing_ms": {
                        "first_query_engine_ms": samples[0],
                        "presentation_floor": floors[0],
                        "initial_index_state": "reopened_in_fresh_process"
                        if args.stores and len(report["arms"]) == 0
                        else "process_already_used",
                        "warm_samples": len(warm),
                        "warm_p50": warm[ceil(len(warm) * 0.50) - 1] if warm else None,
                        "warm_p95": warm[ceil(len(warm) * 0.95) - 1] if warm else None,
                        "warm_repeats": args.warm_repeats,
                        "warm_round_p95": [row[ceil(n * 0.95) - 1] for row in rounds],
                        "case_order": [case["id"] for case in cases],
                        "per_case_rounds": [
                            samples[i : i + n] for i in range(0, len(samples), n)
                        ],
                    },
                    "failed_cases": sorted(
                        set(warm_failures)
                        | {
                            row["id"]
                            for row in results
                            if row["status"] in {"error", "empty"}
                        }
                    ),
                    "summary": summaries,
                    "queries": observations,
                }
                save()
    report["status"] = acceptance_status(report, reused_stores=bool(args.stores))
    report["valid_for_acceptance"] = report["status"] == "complete"
    save()


if __name__ == "__main__":
    main()
