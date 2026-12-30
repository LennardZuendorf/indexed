"""Compare lexical and Indexed evidence retrieval on the live dogfood scope."""

import argparse
import asyncio
from importlib.metadata import version
import json
from pathlib import Path
import platform
import random
import shutil
from time import perf_counter

from corpus import COLLECTIONS, Passage, digest, docstores, git, load_passages
from ranking import (
    MODEL,
    SCAN_FLOOR,
    SHORTLIST,
    WIDE_LIST,
    CrossEncoder,
    anchors,
    distinct,
    scan,
)


def normal(text: str) -> str:
    return " ".join(text.casefold().split())


def indexed_passages(payload: dict) -> list[Passage]:
    status = {source["collection"]: source["status"] for source in payload["sources"]}
    if (
        payload["schema"] != "indexed.search/1"
        or status != dict.fromkeys(COLLECTIONS, "ok")
        or payload["collection_errors"]
    ):
        raise ValueError(
            f"Unexpected Indexed scope {status}: {payload['collection_errors']}"
        )
    return [
        Passage(COLLECTIONS[doc["collection"]], doc["id"], hit["chunk"], hit["text"])
        for doc in payload["documents"]
        for hit in doc["hits"]
    ]


def product_measurement(case, variant, payload, k, elapsed_ms):
    indexed_passages(payload)
    shown = [
        Passage(COLLECTIONS[doc["collection"]], doc["id"], hit["chunk"], hit["text"])
        for doc in payload["documents"][:k]
        for hit in [*doc["hits"], *doc.get("supporting_passages", [])]
    ]
    stages = payload.get("ranking", [])
    rerank_attempts = sum(row["rerank"].get("candidates", 0) for row in stages)
    result = measurement(
        case, variant, shown, shown, len(shown), elapsed_ms, rerank_attempts
    )
    result.pop("candidate_covered")
    result.pop("candidate_count")
    result.update(
        ranking_stages=stages,
        abstained=payload.get("abstained", False),
        wire_bytes=len(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        ),
    )
    return result


def exact_admission_probe(case, payload, passages, k):
    """Estimate admission opportunity independently of the product ranking arms."""
    hits = indexed_passages(payload)
    present = {passage.key for passage in hits}
    priority = anchors(case["query"])
    exact = [
        passage
        for passage in passages
        if passage.key not in present and priority(passage)
    ]
    admitted = scan(case["query"], exact, k) if exact else []
    shown = [*admitted, *distinct(hits)][:k]
    return {
        "documents": [list(passage.key) for passage in admitted],
        "evidence_found": sum(
            any(covers(passage, claim) for passage in shown)
            for claim in case["evidence"]
        ),
    }


def covers(passage: Passage, evidence: dict) -> bool:
    return passage.key == (evidence["source"], evidence["id"]) and all(
        normal(fragment) in normal(passage.text) for fragment in evidence["contains"]
    )


def measurement(case, variant, ranking, candidates, k, elapsed_ms, reranked=0):
    shown = ranking[:k]
    required = case["evidence"]
    return {
        "id": case["id"],
        "task": case["task"],
        "variant": variant,
        "required": len(required),
        "covered": sum(any(covers(p, row) for p in shown) for row in required),
        "candidate_covered": sum(
            any(covers(p, row) for p in candidates) for row in required
        ),
        "candidate_count": len(candidates),
        "returned": len(shown),
        "elapsed_ms": round(elapsed_ms, 3),
        "cross_encoder_pairs": reranked,
        "evidence_bytes": sum(len(p.text.encode()) for p in shown),
        "ranked": [
            {"source": p.source, "id": p.document, "chunk": p.chunk} for p in shown
        ],
    }


def summarize(rows: list[dict]):
    from indexed.eval.mixed import percentile

    result = {}
    for variant in sorted({row["variant"] for row in rows}):
        samples = [row for row in rows if row["variant"] == variant]
        positives = [row for row in samples if row["required"]]
        negatives = [row for row in samples if not row["required"]]
        required = sum(row["required"] for row in positives)
        times = sorted(row["elapsed_ms"] for row in samples)
        result[variant] = {
            "complete_tasks": sum(
                row["covered"] == row["required"] for row in positives
            ),
            "answerable_tasks": len(positives),
            "evidence_found": sum(row["covered"] for row in positives),
            "candidate_evidence_found": (
                sum(row["candidate_covered"] for row in positives)
                if all("candidate_covered" in row for row in positives)
                else None
            ),
            "required_evidence": required,
            "unanswerable_with_results": sum(
                bool(row["returned"]) for row in negatives
            ),
            "unanswerable_tasks": len(negatives),
            "p50_ms": round(percentile(times, 0.5), 3),
            "p95_ms": round(percentile(times, 0.95), 3),
            "cross_encoder_pairs": sum(row["cross_encoder_pairs"] for row in samples),
            "evidence_bytes": sum(row["evidence_bytes"] for row in samples),
        }
    return result


async def benchmark(args, fixture, passages):
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    k = fixture["k"]
    cross = None if args.skip_rerank or args.product_ranking else CrossEncoder(k)
    transport = StdioTransport(
        command=str(args.mcp),
        args=["run", "--workspace", str(args.workspace), "--no-banner"],
        cwd=str(args.workspace),
        keep_alive=False,
        env={
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "INDEXED__CORE__V2__RANKING__MODE": "hybrid",
            "INDEXED__CORE__V2__RERANK__ENABLED": "false",
            "INDEXED__CORE__V2__SEARCH__MAX_DOCS": "10",
        },
    )
    rows = []
    cold = perf_counter()
    async with Client(transport, timeout=180) as client:

        async def retrieve(query, options=None):
            response = await client.call_tool(
                "search", {"query": query, "min_relevance": 0.45, **(options or {})}
            )
            if response.is_error:
                raise ValueError("MCP search failed")
            return response.structured_content or json.loads(response.content[0].text)

        await retrieve("Indexed collection selection and indexing")
        warmup_ms = (perf_counter() - cold) * 1000
        rng = random.Random(args.seed)
        for repeat in range(1, args.passes + 1):
            cases = list(fixture["cases"])
            rng.shuffle(cases)
            for case in cases:
                query = case["query"]
                if args.product_ranking:
                    variants = [
                        ("hybrid", False, False),
                        ("prerank", True, False),
                        ("rerank", False, True),
                        ("both", True, True),
                    ]
                    rng.shuffle(variants)
                    for name, prerank, rerank in variants:
                        if args.skip_rerank and rerank:
                            continue
                        started = perf_counter()
                        payload = await retrieve(
                            query,
                            {
                                "prerank": prerank,
                                "rerank": rerank,
                                "evidence_mode": "lead",
                                "max_response_bytes": 50000,
                            },
                        )
                        result = product_measurement(
                            case, name, payload, k, (perf_counter() - started) * 1000
                        )
                        if name == "hybrid":
                            result["exact_admission_probe"] = exact_admission_probe(
                                case, payload, passages, k
                            )
                        rows.append(dict(result, repeat=repeat))
                    write_report(
                        args.out,
                        {
                            "schema": "indexed.dogfood-task-results/1",
                            "complete": False,
                            "cases": rows,
                        },
                    )
                    continue
                started = perf_counter()
                lexical = scan(query, passages, k)
                observations = [
                    measurement(
                        case,
                        "lexical-scan",
                        lexical,
                        lexical,
                        k,
                        (perf_counter() - started) * 1000,
                    )
                ]
                started = perf_counter()
                retrieved = indexed_passages(await retrieve(query))
                hybrid = distinct(retrieved)[:WIDE_LIST]
                retrieval_ms = (perf_counter() - started) * 1000
                observations.append(
                    measurement(case, "indexed-hybrid", hybrid, hybrid, k, retrieval_ms)
                )
                started = perf_counter()
                # Keep the strongest exact passage within the same candidate documents.
                pool = {passage.key for passage in hybrid}
                priority = anchors(query)
                selected = distinct(
                    sorted(
                        (p for p in retrieved if p.key in pool),
                        key=priority,
                        reverse=True,
                    )
                )[:SHORTLIST]
                selection_ms = (perf_counter() - started) * 1000
                observations.append(
                    measurement(
                        case,
                        "indexed-prerank",
                        selected,
                        selected,
                        k,
                        retrieval_ms + selection_ms,
                    )
                )
                if cross:
                    variants = [
                        ("indexed-wide-rerank", hybrid, 0),
                        ("indexed-prefix-rerank", hybrid[:SHORTLIST], 0),
                        ("indexed-prerank-rerank", selected, selection_ms),
                    ]
                    rng.shuffle(variants)
                    for name, candidates, extra_ms in variants:
                        started = perf_counter()
                        ranked = cross.rank(query, candidates)
                        elapsed_ms = (
                            retrieval_ms + extra_ms + (perf_counter() - started) * 1000
                        )
                        observations.append(
                            measurement(
                                case,
                                name,
                                ranked,
                                candidates,
                                k,
                                elapsed_ms,
                                len(candidates),
                            )
                        )
                rows.extend(dict(row, repeat=repeat) for row in observations)
    return rows, round(warmup_ms, 3)


def write_report(path, report):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument(
        "--store", type=Path, default=Path.home() / ".indexed/data/collections"
    )
    parser.add_argument("--mcp", type=Path, default=shutil.which("indexed-mcp"))
    parser.add_argument(
        "--tasks", type=Path, default=Path(__file__).with_name("tasks.json")
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--passes", type=int, default=1)
    parser.add_argument("--case", action="append", dest="cases")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--skip-rerank", action="store_true")
    parser.add_argument(
        "--product-ranking",
        action="store_true",
        help="Compare the installed search policy across four ranking arms.",
    )
    args = parser.parse_args()
    if not args.mcp or args.passes < 1:
        parser.error("Provide indexed-mcp and use at least one pass")
    args.workspace = args.workspace.resolve()
    task_hash = digest(args.tasks)
    benchmark_files = Path(__file__).parent
    harness = {path.name: digest(path) for path in sorted(benchmark_files.glob("*.py"))}
    definition = args.workspace / "indexed.toml"
    definition_hash = digest(definition)
    fixture = json.loads(args.tasks.read_bytes())
    if fixture["schema"] != "indexed.dogfood-tasks/1":
        raise ValueError("Unsupported dogfood task schema")
    case_ids = [case["id"] for case in fixture["cases"]]
    if not case_ids or len(set(case_ids)) != len(case_ids):
        raise ValueError("Tasks must contain unique case IDs")
    if args.cases:
        if set(args.cases) - set(case_ids):
            parser.error("--case names must exist in the frozen task file")
        fixture["cases"] = [
            case for case in fixture["cases"] if case["id"] in args.cases
        ]
    revision = git(args.workspace, "rev-parse", "HEAD")
    paths = docstores(args.workspace, args.store, revision)
    passages, corpus = load_passages(paths)
    for case in fixture["cases"]:
        for claim in case["evidence"]:
            if not any(covers(passage, claim) for passage in passages):
                raise ValueError(
                    f"{case['id']}: rubric passage is missing for {claim['id']}"
                )
    rows, warmup_ms = asyncio.run(benchmark(args, fixture, passages))
    if (
        digest(args.tasks) != task_hash
        or digest(definition) != definition_hash
        or git(args.workspace, "rev-parse", "HEAD") != revision
        or docstores(args.workspace, args.store, revision) != paths
        or any(digest(path) != corpus[name]["sha256"] for name, path in paths.items())
    ):
        raise ValueError("Benchmark inputs changed during measurement")
    report = {
        "schema": "indexed.dogfood-task-results/1",
        "complete": True,
        "indexed_version": version("indexed-sh"),
        "revision": revision,
        "definition_sha256": definition_hash,
        "tasks_sha256": task_hash,
        "harness_sha256": harness,
        "corpus": corpus,
        "model": None if args.skip_rerank else MODEL,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "llama_index_core": version("llama-index-core"),
            "torch": version("torch"),
        },
        "policy": {
            "k": fixture["k"],
            "indexed_floor": 0.45,
            "scan_floor": SCAN_FLOOR,
            "shortlist": SHORTLIST,
            "wide": WIDE_LIST if not args.product_ranking else None,
            "product_ranking": args.product_ranking,
            "case_ids": [case["id"] for case in fixture["cases"]],
            "max_response_bytes": 50000 if args.product_ranking else None,
            "passes": args.passes,
            "seed": args.seed,
        },
        "indexed_warmup_ms": warmup_ms,
        "summary": summarize(rows),
        "by_task": {
            task: summarize([row for row in rows if row["task"] == task])
            for task in sorted({row["task"] for row in rows})
        },
        "cases": rows,
    }
    write_report(args.out, report)
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
