"""Frozen #463 corpus validation, public-payload scoring and offline replay."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import mean
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from indexed.eval.metrics import first_relevant_rank, reciprocal_rank

Record = dict[str, Any]
Key = tuple[str, str]
ARMS = ("dense", "bm25", "hybrid", "hybrid_minilm")


def _key(row: Record) -> Key:
    return row["collection"], row["id"]


def load_fixture(root: Path) -> tuple[Record, list[Record], dict[Key, Record]]:
    """Check all declared bytes, fixture identities, scopes and passage labels."""
    freeze = json.loads((root / "freeze.json").read_bytes())
    cases_bytes = (root / "cases.json").read_bytes()
    if sha256(cases_bytes).hexdigest() != freeze["cases_sha256"]:
        raise ValueError("cases hash mismatch")
    cases = json.loads(cases_bytes)
    documents: dict[Key, Record] = {}
    paths = set()
    for doc in freeze["documents"]:
        path = root / doc["path"]
        if _key(doc) in documents or path in paths:
            raise ValueError(f"duplicate document ID or path: {doc}")
        if sha256(path.read_bytes()).hexdigest() != doc["sha256"]:
            raise ValueError(f"file hash mismatch: {path}")
        documents[_key(doc)] = doc
        paths.add(path)
    if paths != {path for path in (root / "corpus").rglob("*") if path.is_file()}:
        raise ValueError("fixture contains files outside the hash manifest")
    collections = {key[0] for key in documents}
    seen = set()
    for case in cases:
        key = case["id"]
        if key in seen:
            raise ValueError(f"duplicate case ID: {key}")
        seen.add(key)
        scope = case["scope"]
        if not scope or len(set(scope)) != len(scope) or not set(scope) <= collections:
            raise ValueError(f"invalid scope: {key}")
        for answer in case["relevant"]:
            if _key(answer) not in documents or answer["collection"] not in scope:
                raise ValueError(f"unresolved relevant source ID: {key}")
            path = root / documents[_key(answer)]["path"]
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".json":
                issue = json.loads(text)
                text = (
                    issue["fields"]["description"] if "key" in issue else issue["body"]
                )
            anchor = answer["anchor"]
            if (
                not anchor
                or anchor not in text
                or sha256(anchor.encode()).hexdigest() != answer["anchor_sha256"]
            ):
                raise ValueError(f"unresolved anchor: {key}")
        if any(_key(row) not in documents for row in case["distractors"]):
            raise ValueError(f"unresolved distractor source ID: {key}")
    return freeze, cases, documents


def _metric(ranked: list[str], relevant: list[str]) -> Record:
    rank = first_relevant_rank(ranked, relevant)
    in_top_five = rank is not None and rank <= 5
    return {
        "rank": rank,
        "hit_at_1": int(rank == 1),
        "hit_at_5": int(in_top_five),
        "mrr_at_5": reciprocal_rank(rank if in_top_five else None),
    }


def _token(identity: Key) -> str:
    return json.dumps(identity, ensure_ascii=False)


def score_case(
    case: Record, payload: Record, passages: dict[Key, list[Record]]
) -> Record:
    """Score the public document order and globally ordered content passages."""
    docs = [_key(doc) for doc in payload["documents"]]
    relevant = case["relevant"]
    admitted_passages: list[Record] = [
        {"collection": key[0], "id": key[1], **passage}
        for key in docs
        for passage in passages.get(key, [])
        if not passage["identity"]
    ]
    ordered_passages = sorted(
        admitted_passages,
        key=lambda row: (-row["relevance"], row["collection"], row["node"]),
    )
    gold = [
        _token((row["collection"], row["node"]))
        for row in ordered_passages
        if any(
            _key(answer) == _key(row) and answer["anchor"] in row["text"]
            for answer in relevant
        )
    ]
    source_states = {source["status"] for source in payload["sources"]}
    abstained = bool(payload.get("abstained"))
    if source_states - {"ok", "empty"}:
        status = "error"
    elif source_states == {"empty"}:
        status = "empty"
    elif relevant:
        status = "scored"
    elif docs:
        status = "wrong_answer"
    else:
        status = "abstained" if abstained else "no_match"
    return {
        "id": case["id"],
        "set": case.get("set"),
        "class": case.get("class"),
        "answerable": bool(relevant),
        "status": status,
        "sources": payload["sources"],
        "abstained": abstained,
        "distractor_admitted": bool(
            set(docs) & {_key(row) for row in case["distractors"]}
        ),
        "scope_violations": [key for key in docs if key[0] not in case["scope"]],
        "documents": _metric(
            [_token(key) for key in docs], [_token(_key(row)) for row in relevant]
        ),
        "passages": _metric(
            [_token((row["collection"], row["node"])) for row in ordered_passages],
            gold,
        ),
        "ranked_docs": docs,
        "ranked_passages": [
            {
                "collection": row["collection"],
                "id": row["id"],
                "node": row["node"],
                "relevance": row["relevance"],
            }
            for row in ordered_passages
        ],
    }


def aggregate(rows: list[Record]) -> Record:
    answerable = [row for row in rows if row["answerable"]]
    negatives = [row for row in rows if not row["answerable"]]
    return {
        "cases": len(rows),
        "answerable": len(answerable),
        "statuses": dict(Counter(row["status"] for row in rows)),
        "negatives": dict(Counter(row["status"] for row in negatives)),
        "distractor_leaks": sum(row["distractor_admitted"] for row in negatives),
        "scope_violations": sum(len(row["scope_violations"]) for row in rows),
        "raw_scope_violations": sum(
            len(row.get("raw_scope_violations", [])) for row in rows
        ),
        "abstained": sum(bool(row.get("abstained")) for row in rows),
        "negative_documents_admitted": sum(
            bool(row.get("ranked_docs")) for row in negatives
        ),
        "healthy_empty_results": sum(
            not row.get("ranked_docs")
            and any(source["status"] == "ok" for source in row.get("sources", []))
            and row["status"] != "error"
            for row in rows
        ),
        "answerable_wrong_top_document": sum(
            bool(row.get("ranked_docs")) and not row["documents"]["hit_at_1"]
            for row in answerable
        ),
        "answerable_with_floor_suppression": sum(
            bool(row.get("suppressed_documents")) or bool(row.get("suppressed_hits"))
            for row in answerable
        ),
        **{
            surface: {
                metric: mean(
                    row[surface][metric] if row["status"] != "error" else 0
                    for row in answerable
                )
                if answerable
                else None
                for metric in ("hit_at_1", "hit_at_5", "mrr_at_5")
            }
            for surface in ("documents", "passages")
        },
    }


def _candidate_collections(trace: Record) -> set[str]:
    return {
        name
        for stage in (
            "dense_retrieved",
            "before_candidate_clip",
            "after_candidate_clip",
            "after_rerank",
        )
        for name in (trace.get(stage) or {})
    }


def compare_quality(
    cases: list[Record], base: list[Record], head: list[Record], *, floor: float
) -> Record:
    """Compare exact ordered counterparts and enforce the release quality gates."""
    fields = ("id", "query", "scope", "relevant", "distractors")
    expected = [tuple(case[key] for key in fields) for case in cases]
    selected: list[list[Record]] = []
    for arm in (base, head):
        if [tuple(row[key] for key in fields) for row in arm] != expected:
            raise ValueError("case identities, labels or order differ")
        rows: list[Record] = []
        for case, observation in zip(cases, arm, strict=True):
            matches = [row for row in observation["results"] if row["floor"] == floor]
            if len(matches) != 1:
                raise ValueError(f"{case['id']} needs exactly one result at {floor}")
            row = matches[0]
            if any(row[key] != case[key] for key in ("id", "set", "class")) or (
                row["answerable"] != bool(case["relevant"])
            ):
                raise ValueError(f"{case['id']} result labels differ")
            trace = observation.get("traces_by_floor", {}).get(
                str(floor), observation.get("trace", {})
            )
            raw_scope = sorted(
                (
                    set(row.get("raw_scope_violations", []))
                    | _candidate_collections(trace)
                )
                - set(case["scope"])
            )
            rows.append({**row, "raw_scope_violations": raw_scope})
        selected.append(rows)
    before, after = selected
    classes = sorted({case["class"] for case in cases})
    pairs = list(zip(before, after, strict=True))
    base_pooled, head_pooled = aggregate(before), aggregate(after)
    by_class = {
        kind: [
            aggregate([row for row in rows if row["class"] == kind])
            for rows in selected
        ]
        for kind in classes
    }
    regressions = [
        {
            "class": kind,
            "surface": surface,
            "metric": metric,
            "before": value,
            "after": newer[surface][metric],
        }
        for kind, (older, newer) in by_class.items()
        for surface in ("documents", "passages")
        for metric, value in older[surface].items()
        if value is not None and newer[surface][metric] < value
    ]
    leaks = [
        b["id"]
        for a, b in pairs
        if not b["answerable"] and not a["ranked_docs"] and b["ranked_docs"]
    ]
    baseline_scope, head_scope = [
        [
            {
                "id": row["id"],
                "raw": row["raw_scope_violations"],
                "public": row["scope_violations"],
            }
            for row in cohort
            if row["scope_violations"] or row["raw_scope_violations"]
        ]
        for cohort in (before, after)
    ]
    failures = [
        row["id"]
        for row in (*before, *after)
        if row["status"] in {"empty", "error"}
        or any(source["status"] != "ok" for source in row.get("sources", []))
    ]
    checks = {
        "nondecreasing_class_metrics": not regressions,
        "strict_pooled_document_hit_at_1": (
            head_pooled["documents"]["hit_at_1"] > base_pooled["documents"]["hit_at_1"]
            if base_pooled["answerable"]
            else False
        ),
        "zero_new_false_positives": not leaks,
        "zero_scope_violations": not (baseline_scope or head_scope),
        "healthy_sources": not failures,
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "pooled": [base_pooled, head_pooled],
        "classes": by_class,
        "class_regressions": regressions,
        "new_false_positives": leaks,
        "scope_violations": head_scope,
        "baseline_scope_violations": baseline_scope,
        "failed_cases": sorted(set(failures)),
        "case_deltas": [
            {
                "id": b["id"],
                **{
                    surface: [a[surface].get("rank"), b[surface].get("rank")]
                    for surface in ("documents", "passages")
                },
                "negative_admitted": None
                if b["answerable"]
                else [bool(a["ranked_docs"]), bool(b["ranked_docs"])],
                "abstained": [a.get("abstained"), b.get("abstained")],
                "first_document": [a["ranked_docs"][:1], b["ranked_docs"][:1]],
                "suppressed_documents": [
                    a.get("suppressed_documents"),
                    b.get("suppressed_documents"),
                ],
            }
            for a, b in pairs
        ],
    }


def acceptance_status(report: Record, *, reused_stores: bool) -> str:
    if reused_stores:
        return "timing_only"
    total_cases = report["expected_cases"]
    complete = (
        report["cases"] == total_cases
        and set(report["arms"]) == set(ARMS)
        and not report["missing_models"]
        and all(
            not row["failed_cases"] and len(row["queries"]) == total_cases
            for row in report["arms"].values()
        )
    )
    return "complete" if complete else "incomplete"


def compare_stages(case: Record, trace: Record, result: Record) -> Record:
    """Locate losses using frozen document IDs and exact passage anchors."""
    if not case["relevant"]:
        return {}
    targets = {_key(answer) for answer in case["relevant"]}
    stages = {
        "retrieval": trace.get("before_candidate_clip")
        if trace.get("dense_retrieved") is None
        else trace["dense_retrieved"],
        "candidate_clip": trace.get("after_candidate_clip"),
        "rerank": trace.get("after_rerank"),
        "grouping": trace.get("raw_grouped"),
        "floor": trace.get("floor_surviving"),
    }
    # Skipped collections keep their original candidates through reranking.
    if stages["rerank"]:
        stages["rerank"] = {**(stages["candidate_clip"] or {}), **stages["rerank"]}
    evidence: Record = {}
    for surface in ("documents", "passages"):
        membership = {
            stage: any(
                (name, row["id"]) in targets
                and (surface == "documents" or row.get("relevant_passage", False))
                for name, rows in candidates.items()
                for row in rows
            )
            for stage, candidates in stages.items()
            if candidates is not None and (stage != "rerank" or candidates)
        }
        rank = result[surface]["rank"]
        reason = (
            "rank"
            if rank is not None
            else next(
                (stage for stage, present in membership.items() if not present),
                "presentation",
            )
        )
        evidence[surface] = {"membership": membership, "reason": reason}
    return evidence


def project(
    case: Record, raw: Record, floor: float, *, trace: Record | None = None
) -> Record:
    """Pair public admissions with the underlying full-precision hit scores."""
    from indexed.core.result_identity import is_identity_text
    from indexed.mcp.formatting import apply_relevance_floor, build_search_payload
    from indexed.utils.provenance import chunk_parts
    from indexed.utils.relevance import unified_relevance

    outcome = apply_relevance_floor(raw, floor)
    payload = build_search_payload(
        outcome.results,
        case["query"],
        sources=[
            {"collection": name, **({"status": "missing"} if name not in raw else {})}
            for name in case["scope"]
        ],
        min_relevance=floor,
        abstained=outcome.abstained,
        suppressed_hits=outcome.rejected_hits,
        suppressed_documents=outcome.rejected_documents,
        top_suppressed_relevance=outcome.top_rejected_relevance,
    )
    stored = {
        (collection, str(doc["id"]), chunk["chunkNumber"]): (
            unified_relevance(chunk["score"], data["scoreKind"]),
            doc,
        )
        for collection, data in outcome.results.items()
        for doc in data.get("results", [])
        for chunk in doc["matchedChunks"]
    }
    passages: dict[Key, list[Record]] = {}
    for doc in payload["documents"]:
        key = _key(doc)
        passages[key] = []
        for hit in doc["hits"]:
            number = hit["chunk"]
            relevance, source = stored[(*key, number)]
            passages[key].append(
                {
                    "node": f"{key[1]}::chunk_{number}",
                    "text": hit["text"],
                    "relevance": relevance,
                    "identity": is_identity_text(
                        hit["text"],
                        document_id=key[1],
                        path=source.get("path"),
                        url=source.get("url"),
                    ),
                }
            )
    result = score_case(case, payload, passages)
    result["floor"] = floor
    raw_collections = raw.keys() | _candidate_collections(trace or {})
    result["raw_scope_violations"] = sorted(raw_collections - set(case["scope"]))
    result["suppressed_hits"] = outcome.rejected_hits
    result["suppressed_documents"] = outcome.rejected_documents
    if trace is not None:

        def grouped(source: Record) -> Record:
            return {
                name: [
                    {
                        "id": str(doc["id"]),
                        "relevant_passage": any(
                            answer["collection"] == name
                            and answer["id"] == str(doc["id"])
                            and any(
                                answer["anchor"] in chunk_parts(chunk)[0]
                                for chunk in doc.get("matchedChunks", [])
                            )
                            for answer in case["relevant"]
                        ),
                    }
                    for doc in data.get("results", [])
                ]
                for name, data in source.items()
            }

        result["stages"] = compare_stages(
            case,
            {
                **trace,
                "raw_grouped": grouped(raw),
                "floor_surviving": grouped(outcome.results),
            },
            result,
        )
    return result


def _recorded_jira_base(root: Path, documents: list[Record]) -> str:
    """Derive a single configured Jira base from agreeing frozen source URLs."""

    dns_label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    authority_pattern = (
        rf"(?:\[[a-fA-F0-9:.]+\]|{dns_label}(?:\.{dns_label})*\.?)(?::[0-9]+)?"
    )

    def parse(value: str) -> tuple[str, str]:
        if not isinstance(value, str) or re.search(r"[\x00-\x20\x7f?#]", value):
            raise ValueError("Invalid recorded Jira URL")
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError as exc:
            raise ValueError("Invalid recorded Jira URL") from exc
        if (
            parts.scheme not in {"https", "http"}
            or not re.fullmatch(authority_pattern, parts.netloc)
            or port == 0
            or not re.fullmatch(r"(?:[A-Za-z0-9._~/-]|%[0-9A-Fa-f]{2})*", parts.path)
        ):
            raise ValueError("Invalid recorded Jira URL")
        segments = [unquote(segment) for segment in parts.path.split("/")]
        if "" in segments[1:-1] or any(
            segment in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9._~-]*", segment)
            for segment in segments
        ):
            raise ValueError("Invalid recorded Jira URL")
        authority = parts.netloc.rsplit(":", 1)[0] if port is not None else parts.netloc
        origin = f"{parts.scheme}://{authority.lower()}"
        if port is not None and port != (443 if parts.scheme == "https" else 80):
            origin += f":{port}"
        return origin, "/".join(segments)

    bases: set[str] = set()
    for row in documents:
        browse_origin, browse_path = parse(row["url"])
        key = row["id"]
        suffix = f"/browse/{key}"
        issue = json.loads((root / row["path"]).read_bytes())
        api_origin, api_path = parse(issue["self"])
        context, separator, resource = api_path.partition("/rest/api/")
        if (
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*-[0-9]+", key)
            or issue["key"] != key
            or not browse_path.endswith(suffix)
            or not separator
            or not resource
            or (browse_origin, browse_path.removesuffix(suffix))
            != (api_origin, context)
        ):
            raise ValueError("Conflicting recorded Jira source URLs")
        bases.add(f"{browse_origin}{context}")
    if len(bases) != 1:
        raise ValueError("Expected one configured base per recorded Jira collection")
    return bases.pop()


def build_indexes(
    root: Path, destination: Path, freeze: Record
) -> tuple[list[Any], Record]:
    """Build ordinary v2 indexes with canonical files and recorded issues."""
    from indexed.connectors.github.github_document_converter import (
        GitHubDocumentConverter,
    )
    from indexed.connectors.jira.unified_jira_document_converter import (
        UnifiedJiraDocumentConverter,
    )
    from indexed.core import engine
    from indexed.eval.canonical import CanonicalFactory
    from indexed.eval.mixed_scope import _FixtureReader
    from indexed.protocols.models import SourceConfig

    class IssueReader(_FixtureReader):
        def read_all_documents(self):
            for issue in super().read_all_documents():
                repo, number = (
                    issue["url"].removeprefix("https://github.com/").split("/issues/")
                )
                yield {**issue, "id": f"{repo}#{number}"}

    class IssueConnector:
        def __init__(self, directory: Path) -> None:
            self.reader = IssueReader(sorted(directory.glob("*.json")))
            self.converter = GitHubDocumentConverter()

    class JiraReader(_FixtureReader):
        def __init__(self, directory: Path, base_url: str) -> None:
            super().__init__(sorted(directory.glob("*.json")))
            self._base_url = base_url

        def read_all_documents(self):
            for path in self._paths:
                yield json.loads(path.read_bytes())

        def get_reader_details(self) -> Record:
            return {
                "type": "jiraCloud",
                "fixture": "recorded",
                "baseUrl": self._base_url,
            }

    class JiraConnector:
        def __init__(self, directory: Path, base_url: str) -> None:
            self.reader = JiraReader(directory, base_url)
            self.converter = UnifiedJiraDocumentConverter()

    def source_type(directory: Path) -> Literal["jiraCloud", "github", "localFiles"]:
        recorded = next(directory.glob("*.json"), None)
        if recorded is None:
            return "localFiles"
        return "jiraCloud" if "key" in json.loads(recorded.read_bytes()) else "github"

    configs = [
        SourceConfig(
            name=name,
            type=source_type(directory),
            base_url_or_path=str(directory),
        )
        for name in sorted({doc["collection"] for doc in freeze["documents"]})
        for directory in [root / "corpus" / name]
    ]
    canonical = {
        cfg.name: CanonicalFactory(Path(cfg.base_url_or_path)) for cfg in configs
    }
    file_collections: set[str] = set()

    def factory(config: Any) -> Any:
        directory = Path(config.base_url_or_path)
        if config.type == "jiraCloud":
            documents = [
                row for row in freeze["documents"] if row["collection"] == config.name
            ]
            return JiraConnector(directory, _recorded_jira_base(root, documents))
        if config.type == "github":
            return IssueConnector(directory)
        converter = canonical[config.name](config)
        file_collections.add(config.name)
        return converter

    summary = engine.create(
        configs,
        engine="2",
        use_cache=False,
        collections_path=str(destination),
        connector_factory=factory,
    )
    return configs, {
        "build": summary,
        "normalized_chunks": {
            name: canonical[name].evidence() for name in sorted(file_collections)
        },
    }


def fixed_inputs(query: str, scope: list[str], collection: str, nodes: Any) -> Record:
    from llama_index.core.schema import MetadataMode

    evidence = {
        "query": query,
        "scope": scope,
        "candidates": [
            {
                "collection": collection,
                "id": row.node.metadata["source_id"],
                "node": row.node.node_id,
                "model_text_sha256": sha256(
                    row.node.get_content(metadata_mode=MetadataMode.EMBED).encode()
                ).hexdigest(),
            }
            for row in nodes
        ],
    }
    return {**evidence, "sha256": sha256(json.dumps(evidence).encode()).hexdigest()}


def run_query(
    destination: Path,
    configs: list[Any],
    case: Record,
    arm: str,
    freeze: Record,
    *,
    floor: float,
    fixed_replay: bool = False,
) -> tuple[Record, Record]:
    """Observe v2 ordered nodes at the clipping and reranking boundaries."""
    from contextlib import ExitStack
    from time import perf_counter_ns
    from unittest.mock import patch

    from indexed.core import engine
    from indexed.core.v2 import retrieval
    from indexed.core.v2.lexical import Bm25Index
    from indexed.core.v2.manifest import HYBRID_SCORE_KIND

    before: dict[str, list[Any]] = {}
    after: dict[str, list[Any]] = {}
    reranked: dict[str, list[Any]] = {}
    rerank_calls: list[Record] = []
    lexical: list[Any] = []
    restricted_unavailable: dict[str, list[str]] = {}
    replay_inputs: dict[str, Any] = {}
    active_collection = ""
    mode = "production"
    finish_product = retrieval._finish
    rerank_product = retrieval._apply_rerank
    fuse_product = retrieval._fuse_candidates

    def describe(node: Any, score: Any) -> Record:
        collection = node.metadata["collection"]
        source_id = node.metadata["source_id"]
        return {
            "node": node.node_id,
            "id": source_id,
            "score": None if score is None else float(score),
            "relevant_passage": any(
                answer["collection"] == collection
                and answer["id"] == source_id
                and answer["anchor"] in node.get_content()
                for answer in case.get("relevant", [])
            ),
        }

    def snapshot(nodes: Any) -> list[Record]:
        return [describe(row.node, row.score) for row in nodes]

    def finish(prepared: Any, nodes: Any, query: str, **kwargs: Any) -> Record:
        nonlocal active_collection
        active_collection = prepared.name
        if arm == "bm25":
            kwargs["score_kind_override"] = HYBRID_SCORE_KIND
        after[prepared.name] = snapshot(nodes)
        if fixed_replay:
            # LlamaIndex assigns new scores on each node wrapper during rerank.
            replay_inputs[prepared.name] = (
                prepared,
                [row.model_copy() for row in nodes],
                kwargs.copy(),
            )
        return finish_product(prepared, nodes, query, **kwargs)

    def sorted_candidates(values: Any, *args: Any, **kwargs: Any) -> list[Any]:
        ranked = sorted(values, *args, **kwargs)
        if ranked and isinstance(values, list) and hasattr(ranked[0][1], "node_id"):
            before[ranked[0][1].metadata["collection"]] = [
                describe(node, score) for score, node in ranked
            ]
        return ranked

    def observe_fusion(prepared: Any, query: str, **kwargs: Any) -> Any:
        # The untreated scorer sorts per-collection (score, TextNode) lists
        # immediately before slicing. Instrument only that fusion call.
        before.update({entry.name: [] for entry in prepared})
        with patch.object(retrieval, "sorted", sorted_candidates, create=True):
            result = fuse_product(prepared, query, **kwargs)
        for name, nodes in result.items():
            if nodes and not before[name]:
                raise RuntimeError(
                    f"No pre-clip trace for nonempty fusion output: {name}"
                )
        return result

    def rerank(nodes: Any, query: str, config: Any) -> Any:
        from sentence_transformers import CrossEncoder

        predict_product = CrossEncoder.predict
        init_product = CrossEncoder.__init__
        call: Record = {
            "collection": active_collection,
            "input": len(nodes),
            "mode": mode,
            "top_n": config.top_n,
            "predict_ms": [],
            "constructor_ms": [],
        }

        def predict(model: Any, *args: Any, **kwargs: Any) -> Any:
            start = perf_counter_ns()
            scores = predict_product(model, *args, **kwargs)
            call["predict_ms"].append((perf_counter_ns() - start) / 1e6)
            return scores

        def init(model: Any, *args: Any, **kwargs: Any) -> None:
            start = perf_counter_ns()
            init_product(model, *args, **kwargs)
            call["constructor_ms"].append((perf_counter_ns() - start) / 1e6)

        with (
            patch.object(CrossEncoder, "predict", predict),
            patch.object(CrossEncoder, "__init__", init),
        ):
            result = rerank_product(nodes, query, config)
        call["output"] = len(result)
        call["predict_calls"] = len(call["predict_ms"])
        rerank_calls.append(call)
        if mode == "production":
            reranked[active_collection] = snapshot(result)
        return result

    restricted_product = retrieval._restricted_cosines

    def restricted(entry: Any, missing_ids: set[str]) -> Any:
        scores = restricted_product(entry, missing_ids)
        if unavailable := sorted(missing_ids - scores.keys()):
            restricted_unavailable[entry.name] = unavailable
        return scores

    def bm25(prepared: Any, query: str, *, max_chunks: int, **_: Any) -> Any:
        from llama_index.core.schema import NodeWithScore

        nodes = {
            (entry.name, node_id): node
            for entry in prepared
            for node_id, node in entry.index.docstore.docs.items()
        }
        ranked = Bm25Index(
            {key: node.get_content() for key, node in nodes.items()}
        ).top(query, len(nodes))
        per_collection: dict[str, list[Any]] = {entry.name: [] for entry in prepared}
        for rank, (key, score) in enumerate(ranked, 1):
            lexical.append({"collection": key[0], "node": key[1], "bm25": score})
            per_collection[key[0]].append(
                NodeWithScore(node=nodes[key], score=1 / rank)
            )
        before.update(
            {name: snapshot(matches) for name, matches in per_collection.items()}
        )
        return {name: matches[:max_chunks] for name, matches in per_collection.items()}

    selected = {config.name: config for config in configs}
    with ExitStack() as stack:
        stack.enter_context(patch.object(retrieval, "_restricted_cosines", restricted))
        stack.enter_context(patch.object(retrieval, "_finish", finish))
        stack.enter_context(patch.object(retrieval, "_apply_rerank", rerank))
        stack.enter_context(
            patch.object(
                retrieval, "_fuse_candidates", bm25 if arm == "bm25" else observe_fusion
            )
        )
        start = perf_counter_ns()
        raw = engine.search(
            case["query"],
            configs=[selected[name] for name in case["scope"]],
            engine="2",
            collections_path=str(destination),
            ranking="dense" if arm == "dense" else "hybrid",
            rerank=arm == "hybrid_minilm",
            max_docs=freeze["max_docs"],
            score_threshold=freeze["raw_threshold"],
            include_matched_chunks=True,
            presentation_floor=floor,
        )
        elapsed = (perf_counter_ns() - start) / 1e6
        replay = {}
        if fixed_replay:
            query = case["query"]
            for mode in ("no_rerank", "guarded_minilm", "unguarded_minilm"):
                replay_raw = dict(raw)
                input_evidence = []
                for active_collection, (
                    prepared,
                    original,
                    options,
                ) in replay_inputs.items():
                    nodes = [row.model_copy() for row in original]
                    input_evidence.append(
                        fixed_inputs(query, case["scope"], active_collection, nodes)
                    )
                    options = options.copy()
                    if mode == "no_rerank":
                        options["rerank_cfg"] = options["rerank_cfg"].model_copy(
                            update={"enabled": False}
                        )
                        options["protect_exact_evidence"] = False
                    elif mode == "unguarded_minilm":
                        options["protect_exact_evidence"] = False
                    replay_raw[active_collection] = finish_product(
                        prepared, nodes, query, **options
                    )
                replay[mode] = {
                    "inputs": input_evidence,
                    "result": project(case, replay_raw, floor),
                }
            if any(
                row["inputs"] != replay["no_rerank"]["inputs"]
                for row in replay.values()
            ):
                raise RuntimeError("Fixed rerank replay inputs differ")
    return raw, {
        "presentation_floor": floor,
        "dense_retrieved": after if arm == "dense" else None,
        "before_candidate_clip": before if arm != "dense" else None,
        "after_candidate_clip": after if arm != "dense" else None,
        "after_rerank": reranked,
        "rerank_calls": rerank_calls,
        "lexical_order": lexical,
        "restricted_missing_or_invalid": restricted_unavailable,
        "rerank_status": {
            name: data["crossEncoderRerank"]
            for name, data in raw.items()
            if "crossEncoderRerank" in data
        },
        "fixed_replay": replay,
        "elapsed_ms_with_observation": elapsed,
    }
