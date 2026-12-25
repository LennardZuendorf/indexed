"""Flat-search baseline for the knowledge-graph gold questions.

The snapshot in ``eval/links/snapshot`` is served to the real GitHub connector
over the mocked wire, indexed with engine v2 and searched hybrid plus rerank:

    uv run python -m indexed.eval.links --out eval/links/baseline.json

Needs the embedding and reranker models in the HuggingFace cache.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from indexed.eval.cases import write_json
from indexed.eval.connector_wire import MockApis, Record

ROOT = Path("eval/links")
#: Only its host names are used; the GitHub records are replaced by the snapshot.
WIRE_CORPUS = Path("eval/connectors/corpus")
COLLECTION = "github"
K = 5


@dataclass(frozen=True)
class Snapshot:
    meta: dict[str, Any]
    items: dict[int, dict[str, Any]]


@dataclass(frozen=True)
class Report:
    k: int
    total: int
    hits: int
    hit_rate: float
    cases: tuple[dict[str, Any], ...]


def load_snapshot(root: Path) -> Snapshot:
    meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    with (root / "items.jsonl").open(encoding="utf-8") as handle:
        items = [json.loads(line) for line in handle]
    return Snapshot(meta=meta, items={item["number"]: item for item in items})


def github_records(snapshot: Snapshot) -> list[Record]:
    """The wire's records; it marks a pull request with ``!``."""
    records = []
    for number, item in sorted(snapshot.items.items()):
        mark = "!" if item["kind"] == "pull_request" else "#"
        records.append(
            Record(
                id=f"{snapshot.meta['repo']}{mark}{number}",
                title=item["title"],
                body=item["body"],
                updated=item["updated_at"],
                comments=tuple(
                    (comment["author"] or "ghost", comment["body"])
                    for comment in item["comments"]
                ),
                attributes={
                    "labels": ", ".join(item["labels"]),
                    "state": item["state"].upper(),
                    "author": item["author"] or "ghost",
                },
            )
        )
    return records


def build_connector(snapshot: Snapshot) -> Any:
    from indexed.connectors.github.connector import GitHubConnector
    from indexed.connectors.github.schema import GitHubConfig

    config = GitHubConfig(
        repos=[snapshot.meta["repo"]], token="mock", include_pull_requests=True
    )
    return GitHubConnector(config)


def _source() -> Any:
    from indexed.protocols.models import SourceConfig

    return SourceConfig.model_validate(
        {"name": COLLECTION, "type": "github", "base_url_or_path": "mock"}
    )


def _configuration() -> Any:
    from indexed.eval.runner import RunConfig

    return RunConfig(collection=COLLECTION, rerank=True, top_k=K)


def run_flat(
    snapshot: Snapshot,
    questions: Sequence[Mapping[str, Any]],
    collections_path: Path,
) -> tuple[dict[str, list[int]], dict[str, Any]]:
    """Index the snapshot and return each question's ranked issue/PR numbers."""
    from indexed.core import engine
    from indexed.eval.runtime_config import evaluation_config
    from indexed.mcp.formatting import build_search_payload

    apis = MockApis(WIRE_CORPUS)
    apis.records["github"] = github_records(snapshot)
    results: dict[str, list[int]] = {}
    with evaluation_config(_configuration()) as applied:
        with apis.installed():
            engine.create(
                [_source()],
                engine="2",
                use_cache=False,
                collections_path=str(collections_path),
                connector_factory=lambda _cfg: build_connector(snapshot),
            )
        for question in questions:
            raw = engine.search(
                question["question"],
                configs=[_source()],
                max_docs=applied["max_docs"],
                include_matched_chunks=True,
                collections_path=str(collections_path),
                ranking="hybrid",
                rerank=True,
            )
            if error := raw.get(COLLECTION, {}).get("error"):
                raise RuntimeError(f"search failed: {error}")
            payload = build_search_payload(raw, question["question"])
            results[question["id"]] = [
                int(document["id"].rsplit("#", 1)[1])
                for document in payload["documents"]
            ]
    return results, applied


def score_flat(
    questions: Sequence[Mapping[str, Any]],
    results: Mapping[str, Sequence[int]],
    k: int = K,
) -> Report:
    """A hit is the question's issue among the first ``k`` documents."""
    cases = []
    for question in questions:
        ranked = list(results[question["id"]])
        issue = question["issue"]
        rank = ranked.index(issue) + 1 if issue in ranked else None
        cases.append(
            {
                "id": question["id"],
                "issue": issue,
                "rank": rank,
                "hit": rank is not None and rank <= k,
                "top": ranked[:k],
            }
        )
    hits = sum(1 for case in cases if case["hit"])
    return Report(
        k=k,
        total=len(cases),
        hits=hits,
        hit_rate=round(hits / len(cases), 6) if cases else 0.0,
        cases=tuple(cases),
    )


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure(root: Path, collections_path: Path) -> dict[str, Any]:
    """The committed baseline report: inputs, configuration and every case."""
    from indexed.eval.runner import _environment

    snapshot = load_snapshot(root / "snapshot")
    path = root / "questions.json"
    questions = json.loads(path.read_text(encoding="utf-8"))["questions"]
    started = time.perf_counter()
    results, applied = run_flat(snapshot, questions, collections_path)
    report = score_flat(questions, results)
    environment = _environment()
    environment.pop("converter_inputs", None)
    return {
        "schema": "indexed.eval.links-baseline.v1",
        "inputs": {
            "items_sha256": _digest(root / "snapshot" / "items.jsonl"),
            "questions_sha256": _digest(path),
            "code_revision": snapshot.meta["code_revision"],
        },
        "configuration": applied,
        "environment": environment,
        "seconds": round(time.perf_counter() - started, 1),
        **asdict(report),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="indexed-links-") as owned:
        report = measure(args.root, Path(owned))
    write_json(args.out, report)
    print(f"hit@{report['k']} {report['hits']}/{report['total']} {report['hit_rate']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
