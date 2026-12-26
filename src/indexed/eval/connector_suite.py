"""Retrieval suite over every connector: real readers, mocked wire, engine v2.

Nine collections — one per registered connector type — are built through
``indexed.core.engine`` from the authored corpus in ``eval/connectors/``. Each
judged query is asked twice:

* ``scope`` — against all nine collections, the way a project search runs. The
  answer has to beat every other source, so this is the headline number.
* ``solo`` — against its own source only, which isolates a connector's chunk
  shape from cross-source competition.

Both report hit@1, hit@k and MRR on the *unfloored* order, plus what survives
the product's abstention floor: ``answered`` (the answer is in the top k AND
clears it) and ``leaked`` (an unanswerable question got documents anyway).

Cases carry a ``split``. Ranking constants may be tuned on ``dev`` only;
``holdout`` exists to say whether the tuning generalised.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple
from unittest.mock import patch

from indexed.eval.connector_wire import HOSTS, PAGE_SIZE, MockApis
from indexed.eval.metrics import PRECISION, first_relevant_rank

SOURCES = (*HOSTS, "localFiles")
SPLITS = ("dev", "holdout")
VIEWS = ("scope", "solo")
CASES_SCHEMA = "indexed.eval.connector-cases.v1"
REPORT_SCHEMA = "indexed.eval.connector-report.v1"
MAX_DOCS = 10


class ConnectorSuiteError(ValueError):
    """The committed cases or corpus cannot support a measurement."""


@dataclass(frozen=True)
class ConnectorCase:
    """One judged query; an empty ``relevant`` means nothing answers it."""

    id: str
    source: str
    kind: str
    split: str
    query: str
    relevant: Tuple[str, ...]


@dataclass(frozen=True)
class ConnectorCases:
    k: int
    abstention_floor: float
    cases: Tuple[ConnectorCase, ...]


def corpus_keys(corpus_dir: Path, apis: MockApis) -> set[str]:
    """Every ``source:document`` key the built scope can return."""
    keys = {
        f"{source}:{record.id.replace('!', '#')}"
        for source, records in apis.records.items()
        for record in records
    }
    files = corpus_dir / "files"
    return keys | {
        f"localFiles:{path.relative_to(files).as_posix()}"
        for path in files.rglob("*")
        if path.is_file()
    }


def load_cases(path: Path, *, known: set[str]) -> ConnectorCases:
    """Load the judgments; refuse gaps in coverage and answers that do not exist."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema") != CASES_SCHEMA:
        raise ConnectorSuiteError(f"{path}: unexpected schema {raw.get('schema')!r}")
    cases = tuple(
        ConnectorCase(
            id=entry["id"],
            source=entry["source"],
            kind=entry["kind"],
            split=entry["split"],
            query=entry["query"],
            relevant=tuple(entry["relevant"]),
        )
        for entry in raw["cases"]
    )
    if len({case.id for case in cases}) != len(cases):
        raise ConnectorSuiteError(f"{path}: duplicate case id")
    for case in cases:
        if case.source not in SOURCES or case.split not in SPLITS:
            raise ConnectorSuiteError(f"{case.id}: unknown source or split")
        if unknown := set(case.relevant) - known:
            raise ConnectorSuiteError(f"{case.id}: not in the corpus: {unknown}")
    for source in SOURCES:
        for split in SPLITS:
            answerable = {
                bool(case.relevant)
                for case in cases
                if (case.source, case.split) == (source, split)
            }
            if answerable != {True, False}:
                raise ConnectorSuiteError(
                    f"{source}/{split} needs answerable and unanswerable cases"
                )
    return ConnectorCases(
        k=int(raw["k"]),
        abstention_floor=float(raw["abstention_floor"]),
        cases=cases,
    )


def build_connector(source: str, corpus_dir: Path) -> Any:
    """The product connector for ``source``, configured like a user would."""
    from indexed.connectors.registry import get_connector_class

    connector = get_connector_class(source)
    if source == "localFiles":
        return connector(path=str(corpus_dir / "files"))
    base = f"https://{HOSTS[source]}"
    account = {"email": "eval@harbor.example", "api_token": "mock"}
    if source == "jira":
        return connector(url=base, query="project = OPS", token="mock")
    if source == "jiraCloud":
        return connector(url=base, query="project = PAY", **account)
    if source == "confluence":
        return connector(url=base, query="space = HB", token="mock")
    if source == "confluenceCloud":
        return connector(url=base, query="space = ENG", **account)
    if source == "outline":
        from indexed.connectors.outline.schema import OutlineConfig

        # Outline takes the page size from the request, so ask for a small one.
        return connector(
            OutlineConfig(url=base, api_token="mock", batch_size=PAGE_SIZE)
        )
    if source == "notion":
        from indexed.connectors.notion.schema import NotionConfig

        return connector(NotionConfig(token="mock"))
    if source == "slack":
        from indexed.connectors.slack.schema import SlackConfig

        # By name and by ID, so both ways of resolving a channel are measured.
        channels = ["depot-floor", "it-help", "C0SOCIALCL"]
        # The token has no config field; the reader takes it from the env here.
        with patch.dict(os.environ, {"SLACK_TOKEN": "xoxb-mock"}):
            # The corpus timestamps are fixed; an age limit would empty it in time.
            return connector(SlackConfig(channels=channels, max_age_days=0))
    from indexed.connectors.github.schema import GitHubConfig

    return connector(
        GitHubConfig(
            repos=["harbor/courier-gateway"], token="mock", include_pull_requests=True
        )
    )


def _source_configs(sources: Sequence[str]) -> List[Any]:
    from indexed.protocols.models import SourceConfig

    return [
        SourceConfig.model_validate(
            {"name": source, "type": source, "base_url_or_path": "mock"}
        )
        for source in sources
    ]


def build_collections(
    corpus_dir: Path, collections_path: Path, *, apis: MockApis
) -> None:
    """Index all nine sources into v2 collections over the mocked wire."""
    from indexed.core import engine
    from indexed.eval.runner import RunConfig
    from indexed.eval.runtime_config import evaluation_config

    with evaluation_config(RunConfig(engine="2")), apis.installed():
        engine.create(
            _source_configs(SOURCES),
            engine="2",
            use_cache=False,
            collections_path=str(collections_path),
            connector_factory=lambda cfg: build_connector(cfg.name, corpus_dir),
        )


def ranked_documents(
    query: str, sources: Sequence[str], collections_path: Path, *, ranking: str
) -> List[Tuple[str, float]]:
    """``(source:document, relevance)`` best first, as the CLI and MCP order them."""
    from indexed.core import engine
    from indexed.mcp.formatting import build_search_payload

    raw = engine.search(
        query,
        configs=_source_configs(sources),
        max_docs=MAX_DOCS,
        include_matched_chunks=True,
        collections_path=str(collections_path),
        ranking=ranking,
        rerank=False,
    )
    if errors := {name: r["error"] for name, r in raw.items() if "error" in r}:
        raise RuntimeError(f"a source did not answer: {errors}")
    return [
        (
            f"{document['collection']}:{document['id']}",
            max(float(hit["relevance"]) for hit in document["hits"]),
        )
        for document in build_search_payload(raw, query)["documents"]
    ]


def observe(
    case: ConnectorCase,
    ranked: Sequence[Tuple[str, float]],
    *,
    view: str,
    k: int,
    floor: float,
    elapsed_ms: float,
) -> Dict[str, Any]:
    """Score one ranking against one judgment."""
    rank = first_relevant_rank([key for key, _ in ranked], case.relevant)
    clears = [key for key, relevance in ranked if relevance >= floor]
    answerable = bool(case.relevant)
    return {
        "case_id": case.id,
        "source": case.source,
        "kind": case.kind,
        "split": case.split,
        "view": view,
        "query": case.query,
        "answerable": answerable,
        "rank": rank,
        "answered": bool(rank and rank <= k and set(case.relevant) & set(clears)),
        "leaked": bool(clears) and not answerable,
        "top": [[key, round(relevance, 4)] for key, relevance in ranked[:k]],
        "elapsed_ms": round(elapsed_ms, 3),
    }


def summarise(observations: Sequence[Mapping[str, Any]], *, k: int) -> Dict[str, Any]:
    """Pooled metrics for any slice of the observations."""
    scored = [row for row in observations if row["answerable"]]
    negative = [row for row in observations if not row["answerable"]]

    def share(hits: int, rows: Sequence[Any]) -> float | None:
        return round(hits / len(rows), PRECISION) if rows else None

    def hit_at(cutoff: int) -> float | None:
        return share(
            sum(1 for r in scored if r["rank"] and r["rank"] <= cutoff), scored
        )

    return {
        "answerable": len(scored),
        "hit@1": hit_at(1),
        f"hit@{k}": hit_at(k),
        "mrr": round(sum(1 / r["rank"] for r in scored if r["rank"]) / len(scored), 6)
        if scored
        else None,
        "answered": share(sum(1 for row in scored if row["answered"]), scored),
        "unanswerable": len(negative),
        "leaked": sum(1 for row in negative if row["leaked"]),
    }


def _slices(observations: Sequence[Mapping[str, Any]], axis: str, *, k: int):
    names = dict.fromkeys(row[axis] for row in observations)
    return {
        name: summarise([row for row in observations if row[axis] == name], k=k)
        for name in names
    }


def run_connector_suite(
    *, cases_path: Path, corpus_dir: Path, collections_path: Path, ranking: str
) -> Dict[str, Any]:
    """Build the nine collections, ask every case, and report per view."""
    from indexed.eval.mixed import percentile
    from indexed.eval.runner import _environment

    apis = MockApis(corpus_dir)
    suite = load_cases(cases_path, known=corpus_keys(corpus_dir, apis))
    build_collections(corpus_dir, collections_path, apis=apis)

    observations: List[Dict[str, Any]] = []
    # The first query pays the model load; it is not a per-query cost.
    ranked_documents("warm up", SOURCES, collections_path, ranking=ranking)
    for view in VIEWS:
        for case in suite.cases:
            sources = SOURCES if view == "scope" else (case.source,)
            started = time.perf_counter()
            ranked = ranked_documents(
                case.query, sources, collections_path, ranking=ranking
            )
            observations.append(
                observe(
                    case,
                    ranked,
                    view=view,
                    k=suite.k,
                    floor=suite.abstention_floor,
                    elapsed_ms=(time.perf_counter() - started) * 1000.0,
                )
            )

    views: Dict[str, Any] = {}
    for view in VIEWS:
        rows = [row for row in observations if row["view"] == view]
        latency = [row["elapsed_ms"] for row in rows]
        views[view] = {
            "pooled": summarise(rows, k=suite.k),
            "by_split": _slices(rows, "split", k=suite.k),
            "by_source": _slices(rows, "source", k=suite.k),
            "by_kind": _slices(rows, "kind", k=suite.k),
            "latency_ms": {
                "p50": percentile(latency, 0.5),
                "p95": percentile(latency, 0.95),
            },
        }
    environment = _environment()
    environment.pop("converter_inputs", None)
    return {
        "schema": REPORT_SCHEMA,
        "policy": {
            "engine": "2",
            "ranking": ranking,
            "k": suite.k,
            "abstention_floor": suite.abstention_floor,
            "max_docs": MAX_DOCS,
        },
        "wire_requests": apis.requests,
        "environment": environment,
        "views": views,
        "cases": observations,
    }


__all__ = [
    "ConnectorCase",
    "ConnectorCases",
    "ConnectorSuiteError",
    "SOURCES",
    "build_collections",
    "build_connector",
    "corpus_keys",
    "load_cases",
    "observe",
    "ranked_documents",
    "run_connector_suite",
    "summarise",
]
