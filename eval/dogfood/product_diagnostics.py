"""Trace installed MCP ranking arms on the frozen live dogfood workspace."""

import argparse
from hashlib import sha256
from importlib.metadata import distribution
import json
import math
from pathlib import Path
import os
import platform
import random
import sys
from time import perf_counter
from unittest.mock import patch
from zipfile import ZipFile

from corpus import COLLECTIONS, Passage, digest, docstores, git, load_passages
from measure import covers, indexed_passages, product_measurement, summarize
from ranking import MODEL, WIDE_LIST

FLOOR = 0.45
CAP_BYTES = 50_000
ARMS = {
    "hybrid": (False, False),
    "prerank": (True, False),
    "rerank": (False, True),
    "both": (True, True),
    "diagnostic-wide-rerank": (False, True),
}


def encoded(data):
    return json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def candidate(node):
    from indexed.core.v2.search_policy import source_id

    return {
        "node": node.node.node_id,
        "document": source_id(node.node),
        "chunk": (node.node.metadata or {}).get("chunk_number"),
        "score": float(node.score) if node.score is not None else None,
    }


def model_scores(pairs, nodes):
    from indexed.core.v2.manifest import RERANK_SCORE_KIND
    from indexed.utils.relevance import unified_relevance

    for pair, node in zip(pairs, nodes, strict=True):
        if node.score is not None and math.isfinite(node.score):
            pair["model_score"] = float(node.score)
            pair["model_relevance"] = unified_relevance(
                pair["model_score"], RERANK_SCORE_KIND
            )


def delivered(case, payload, k):
    from indexed.mcp.formatting import compact_search_json

    docs = payload["documents"][:k]
    wire_bytes = len(compact_search_json(payload).encode())
    if wire_bytes > CAP_BYTES:
        raise ValueError(f"{case['id']}: response exceeded its evidence budget")
    return {
        "evidence": [
            claim
            for claim in case["evidence"]
            if any(
                covers(
                    Passage(
                        COLLECTIONS[doc["collection"]],
                        doc["id"],
                        hit["chunk"],
                        hit["text"],
                    ),
                    claim,
                )
                for doc in docs
                for hit in [*doc["hits"], *doc.get("supporting_passages", [])]
            )
        ],
        "documents": [
            {
                "collection": doc["collection"],
                "document": doc["id"],
                "score_kind": doc["score_kind"],
                "hits": [
                    {
                        **{
                            key: hit[key]
                            for key in ("chunk", "score", "relevance", "locator", "ref")
                            if key in hit
                        },
                        "text_sha256": sha256(hit["text"].encode()).hexdigest(),
                    }
                    for hit in doc["hits"]
                ],
            }
            for doc in docs
        ],
        "budget": payload["evidence"],
        "wire_bytes": wire_bytes,
        "floor": {
            key: payload[key]
            for key in (
                "min_relevance",
                "abstained",
                "suppressed_hits",
                "suppressed_documents",
                "top_suppressed_relevance",
            )
            if key in payload
        },
    }


def exact_opportunity(case, loaded, pools, baseline, k):
    """Probe scoped exact admission separately from ranking and floor decisions."""
    from llama_index.core.schema import NodeWithScore

    from indexed.core.v2.manifest import HYBRID_SCORE_KIND
    from indexed.core.v2.search_policy import exact_candidates, source_id
    from indexed.utils.relevance import unified_relevance

    presented = {(doc["collection"], doc["id"]) for doc in baseline["documents"][:k]}
    baseline_passages = [
        Passage(COLLECTIONS[doc["collection"]], doc["id"], hit["chunk"], hit["text"])
        for doc in baseline["documents"][:k]
        for hit in doc["hits"]
    ]
    witnesses = []
    additional_passages = []
    injections = []
    for name, collection in loaded.items():
        query = case["query"]
        source_type = collection.manifest.reader.type
        pool = pools[name]
        fused_documents = {source_id(node.node) for node in pool}
        in_pool = exact_candidates(query, pool, source_type)
        above_floor = exact_candidates(
            query,
            [
                node
                for node in pool
                if unified_relevance(float(node.score or 0), HYBRID_SCORE_KIND) >= FLOOR
            ],
            source_type,
        )
        stored = [NodeWithScore(node=node) for node in collection.docs.values()]
        scoped_exact = exact_candidates(query, stored, source_type)
        additional = set(scoped_exact) - {
            doc_id for collection_name, doc_id in presented if collection_name == name
        }
        for doc_id, node in scoped_exact.items():
            if doc_id not in fused_documents:
                injections.append(
                    Passage(
                        COLLECTIONS[name],
                        doc_id,
                        node.node.metadata["chunk_number"],
                        node.node.get_content(),
                    )
                )
            witnesses.append(
                {
                    "collection": name,
                    "document": doc_id,
                    "stored_exact_chunk": (node.node.metadata or {}).get(
                        "chunk_number"
                    ),
                    "fused_exact_chunk": candidate(in_pool[doc_id])
                    if doc_id in in_pool
                    else None,
                    "fused_exact_chunk_clearing_floor": candidate(above_floor[doc_id])
                    if doc_id in above_floor
                    else None,
                    "document_in_fused_pool": doc_id in fused_documents,
                    "in_hybrid_top_k": (name, doc_id) in presented,
                }
            )
        additional_passages.extend(
            Passage(
                COLLECTIONS[name],
                source_id(node.node),
                node.node.metadata["chunk_number"],
                node.node.get_content(),
            )
            for node in stored
            if source_id(node.node) in additional
        )
    return {
        "scoped_exact_witnesses": witnesses,
        "outside_fused_pool": [
            {"collection": row["collection"], "document": row["document"]}
            for row in witnesses
            if not row["document_in_fused_pool"]
        ],
        "unscored_injection": {
            "witnesses": [
                {
                    "source": passage.source,
                    "document": passage.document,
                    "chunk": passage.chunk,
                }
                for passage in injections[:k]
            ],
            "witnessed_claims": [
                claim
                for claim in case["evidence"]
                if any(covers(witness, claim) for witness in injections[:k])
            ],
        },
        "additional_claims_available_in_stored_exact_documents": [
            claim
            for claim in case["evidence"]
            if not any(covers(p, claim) for p in baseline_passages)
            and any(covers(p, claim) for p in additional_passages)
        ],
    }


def retrieve(search, query, prerank, rerank):
    payload = search(
        query=query,
        prerank=prerank,
        rerank=rerank,
        evidence_mode="lead",
        max_response_bytes=CAP_BYTES,
        min_relevance=FLOOR,
    )
    if error := payload.get("error"):
        raise ValueError(f"MCP search failed for {query!r}: {error}")
    indexed_passages(payload)
    if payload["query"] != query or payload["min_relevance"] != FLOOR:
        raise ValueError("MCP changed the benchmark query or floor")
    if payload["evidence"]["max_response_bytes"] != CAP_BYTES:
        raise ValueError("MCP did not apply the benchmark byte budget")
    return payload


def trace_arm(search, query, variant, width):
    from indexed.core.v2 import retrieval, search_policy
    from indexed.core.v2.manifest import HYBRID_SCORE_KIND

    prerank, rerank = ARMS[variant]
    model_pairs = []
    stages = {}
    loaded = {}
    directories = {}
    pools = {}
    names_by_node = {}
    fuse = retrieval._fuse_candidates
    finish = retrieval._finish
    score = retrieval._apply_rerank

    def observe_prepare(base, name, actual_query, **kwargs):
        if (
            actual_query != query
            or kwargs["changed_since"] is not None
            or kwargs["git_rerank"] is not None
        ):
            raise ValueError(
                "Trace requires the original query and unfiltered hybrid retrieval"
            )
        directories[name] = (base / name).resolve()
        return prepare(base, name, actual_query, **kwargs)

    def observe_fusion(prepared, actual_query, *, max_chunks, allow_lexical_only):
        if pools or actual_query != query or not allow_lexical_only:
            raise ValueError("Unexpected hybrid fusion options")
        full = fuse(
            prepared,
            actual_query,
            max_chunks=None,
            allow_lexical_only=allow_lexical_only,
        )
        pools.update(full)
        for entry in prepared:
            loaded[entry.name] = entry.collection
        if rerank:
            names_by_node.update(
                (id(node.node), name) for name, pool in full.items() for node in pool
            )
        # Preserve the product's actual cap on the unmodified hybrid arm.
        return (
            full
            if max_chunks is None
            else {name: pool[: max(max_chunks, 1)] for name, pool in full.items()}
        )

    def observe_finish(prepared, nodes, actual_query, **kwargs):
        result = finish(prepared, nodes, actual_query, **kwargs)
        stages[prepared.name] = {
            "ranking": result.get("rankingStages"),
            "before_grouping": [candidate(node) for node in nodes],
            "after_grouping": [
                {
                    "document": doc["id"],
                    "hit_chunks": [hit["chunkNumber"] for hit in doc["matchedChunks"]],
                }
                for doc in result["results"]
            ],
            "score_kind": result["scoreKind"],
        }
        return result

    def observe_score(nodes, actual_query, config):
        from llama_index.core.schema import MetadataMode

        if model_pairs or actual_query != query:
            raise ValueError("Unexpected neural evaluation call")
        for node in nodes:
            model_pairs.append(
                {
                    "collection": names_by_node[id(node.node)],
                    "input": candidate(node),
                    "text_sha256": sha256(
                        node.node.get_content(metadata_mode=MetadataMode.EMBED).encode()
                    ).hexdigest(),
                    "model_relevance": None,
                    "model_score": None,
                }
            )
        scored = score(nodes, actual_query, config)
        if scored:
            model_scores(model_pairs, nodes)
        return scored

    prepare = retrieval._prepare
    started = perf_counter()
    with (
        patch.object(retrieval, "_prepare", observe_prepare),
        patch.object(retrieval, "_fuse_candidates", observe_fusion),
        patch.object(retrieval, "_finish", observe_finish),
        patch.object(retrieval, "_apply_rerank", observe_score),
        patch.object(search_policy, "RERANK_CANDIDATES", width),
    ):
        payload = retrieve(search, query, prerank, rerank)
    elapsed_ms = (perf_counter() - started) * 1000
    if pools.keys() != COLLECTIONS.keys() or stages.keys() != COLLECTIONS.keys():
        raise ValueError(f"{variant}: failed to trace the complete hybrid scope")
    if not rerank and any(
        stage["score_kind"] != HYBRID_SCORE_KIND for stage in stages.values()
    ):
        raise ValueError(f"{variant}: unexpected base score kind")
    if rerank and len(model_pairs) > width:
        raise ValueError(f"{variant}: reranked beyond the expected shortlist")
    if not prerank and rerank and not model_pairs:
        raise ValueError(f"{variant}: missing cross-encoder inputs")
    return (
        payload,
        pools,
        loaded,
        directories,
        {
            "stages": stages,
            "model_pairs": model_pairs,
            "elapsed_ms": round(elapsed_ms, 3),
        },
    )


def corpus_files(paths):
    return {
        source: {
            str(path.relative_to(directory)): digest(path)
            for path in [
                directory / "manifest.json",
                *sorted((directory / "storage").rglob("*")),
            ]
            if path.is_file()
        }
        for source, docstore in paths.items()
        for directory in [docstore.parent.parent]
    }


def provenance(wheel):
    from indexed.core import engine
    from indexed.core.v2 import retrieval, search_policy
    from indexed.mcp import formatting, tools

    dist = distribution("indexed-sh")
    modules = (engine, retrieval, search_policy, formatting, tools)
    installed = {}
    for module in modules:
        path = Path(module.__file__).resolve()
        installed[module.__name__] = {"path": str(path), "sha256": digest(path)}
    direct = json.loads(dist.read_text("direct_url.json") or "{}")
    result = {
        "version": dist.version,
        "editable": bool(direct.get("dir_info", {}).get("editable", False)),
        "interpreter": sys.executable,
        "modules": installed,
    }
    if wheel is not None:
        with ZipFile(wheel) as archive:
            for name, module in installed.items():
                if (
                    sha256(archive.read(name.replace(".", "/") + ".py")).hexdigest()
                    != module["sha256"]
                ):
                    raise ValueError(f"Installed {name} differs from provided wheel")
        result["wheel_sha256"] = digest(wheel)
    return result


def model_receipt(model):
    from indexed.core.model_cache import _select_cached_snapshot

    snapshot = _select_cached_snapshot(model, require_weights=False)
    if snapshot is None:
        raise ValueError(f"Model {model} is missing from the offline cache")
    return {
        "model": model,
        "snapshot": snapshot.name,
        "files": {
            str(path.relative_to(snapshot)): digest(path)
            for path in sorted(snapshot.rglob("*"))
            if path.is_file()
        },
    }


def benchmark(args, cases, k, paths, search_cfg):
    from indexed.cli.search_sources import declare_sources, scope_of
    from indexed.core.engine import status
    from indexed.core.v2.search_policy import RERANK_CANDIDATES
    from indexed.mcp.scope import scope_from_workspace
    from indexed.mcp.tools import _run_search, _source_config

    expected_dirs = {
        collection: paths[source].parent.parent.resolve()
        for collection, source in COLLECTIONS.items()
    }
    scope = scope_from_workspace(args.workspace, "--workspace")
    if (
        scope.collections_path.resolve() != args.store
        or set(scope.names or ()) != COLLECTIONS.keys()
    ):
        raise ValueError(
            "MCP's workspace or store does not match the frozen dogfood corpus"
        )
    store = str(scope.collections_path)
    statuses = status(scope.intended_names, collections_path=store)
    names, unresolved = scope_of(scope.selection, statuses)
    declarations = declare_sources(
        names=names, statuses=statuses, unresolved=unresolved
    )
    by_name = {item.name: item for item in statuses}
    configs = [
        _source_config(name, by_name[name])
        for item in declarations
        if "status" not in item
        and (name := str(item["collection"])) in by_name
        and by_name[name].indexers
    ]
    if {config.name for config in configs} != COLLECTIONS.keys():
        raise ValueError("The complete live dogfood scope must be searchable")

    def search(query, **options):
        return _run_search(
            query,
            configs,
            search_cfg,
            store,
            workspace=scope.workspace,
            sources=declarations,
            **options,
        )

    rows = []
    traces = []
    randomizer = random.Random(args.seed)
    names = [
        name for name, (_, rerank) in ARMS.items() if not (args.skip_rerank and rerank)
    ]
    retrieve(search, "Indexed collection selection and indexing", False, False)
    for repeat in range(1, args.passes + 1):
        order = cases.copy()
        randomizer.shuffle(order)
        for case in order:
            print(f"Tracing {case['id']} (pass {repeat})", file=sys.stderr, flush=True)
            variants = names.copy()
            randomizer.shuffle(variants)
            query = case["query"]
            trace = {"id": case["id"], "query": query, "repeat": repeat, "arms": {}}
            arm_hashes = {}
            for name in variants:
                width = (
                    args.wide_shortlist
                    if name == "diagnostic-wide-rerank"
                    else RERANK_CANDIDATES
                )
                payload, pools, loaded, directories, arm = trace_arm(
                    search, query, name, width
                )
                if directories != expected_dirs:
                    raise ValueError(
                        f"{case['id']}: installed search loaded a different checkout generation"
                    )
                fused = {
                    collection: [candidate(node) for node in pool]
                    for collection, pool in pools.items()
                }
                fingerprint = sha256(encoded(fused)).hexdigest()
                arm_hashes[name] = fingerprint
                arm.update(
                    fused_pool_sha256=fingerprint,
                    shortlist_limit=width,
                    delivery=delivered(case, payload, k),
                )
                trace["arms"][name] = arm
                rows.append(
                    dict(
                        product_measurement(case, name, payload, k, arm["elapsed_ms"]),
                        repeat=repeat,
                    )
                )
                if name == "hybrid":
                    trace["fused_pool"] = fused
                    trace["fused_pool_documents"] = {
                        collection: len({row["document"] for row in pool})
                        for collection, pool in fused.items()
                    }
                    trace["exact_admission_probe"] = exact_opportunity(
                        case, loaded, pools, payload, k
                    )
            if len(set(arm_hashes.values())) != 1:
                raise ValueError(
                    f"{case['id']}: arms did not share the same ordered fused pool"
                )
            if "rerank" in trace["arms"]:
                narrow = trace["arms"]["rerank"]["model_pairs"]
                wide = trace["arms"]["diagnostic-wide-rerank"]["model_pairs"]
                inputs = ("collection", "input", "text_sha256")
                if [tuple(pair[key] for key in inputs) for pair in narrow] != [
                    tuple(pair[key] for key in inputs) for pair in wide[: len(narrow)]
                ]:
                    raise ValueError(
                        f"{case['id']}: wider shortlist changed the narrow prefix"
                    )
            traces.append(trace)
    return traces, rows


def main():
    from indexed.cli.composition import register_app_config
    from indexed.config import get_config
    from indexed.core.v2._common import (
        resolve_ranking_config,
        resolve_rerank_config,
        resolve_search_config,
    )
    from indexed.core.v2.search_policy import RERANK_CANDIDATES

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument(
        "--store",
        type=Path,
        default=Path.home() / ".indexed/data/collections",
        help="MCP collection store, or a byte-identical writable copy.",
    )
    parser.add_argument(
        "--tasks", type=Path, default=Path(__file__).with_name("tasks.json")
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--wheel",
        type=Path,
        help="Record the candidate wheel digest and verify the traced modules.",
    )
    parser.add_argument(
        "--case",
        action="append",
        help="Run only the selected case ID. Repeat to select more cases.",
    )
    parser.add_argument("--passes", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--wide-shortlist", type=int, default=WIDE_LIST)
    parser.add_argument(
        "--skip-rerank",
        action="store_true",
        help="Run hybrid, pre-ranking and exact admission using the cached embedding model only.",
    )
    args = parser.parse_args()
    if args.passes < 1 or args.wide_shortlist <= RERANK_CANDIDATES:
        parser.error(
            f"Use at least one pass and a wide shortlist greater than {RERANK_CANDIDATES}"
        )
    for key in ("workspace", "store", "tasks", "out", "wheel"):
        if (path := getattr(args, key)) is not None:
            setattr(args, key, path.resolve())
    os.chdir(args.workspace)
    os.environ.update(
        {
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "INDEXED__CORE__V2__RANKING__MODE": "hybrid",
            "INDEXED__CORE__V2__RERANK__ENABLED": "false",
            "INDEXED__CORE__V2__SEARCH__MAX_DOCS": "10",
        }
    )
    register_app_config(get_config())
    search_cfg = resolve_search_config()
    ranking_cfg = resolve_ranking_config()
    rerank_cfg = resolve_rerank_config()
    if (
        search_cfg.max_docs != 10
        or ranking_cfg.mode != "hybrid"
        or rerank_cfg.enabled
        or rerank_cfg.model != MODEL
        or search_cfg.git_provenance
        or search_cfg.git_line_blame
        or search_cfg.git_rerank
        or search_cfg.score_threshold != 0
    ):
        raise ValueError(
            "Use the documented hybrid scope and model with Git flags and the cosine threshold disabled"
        )
    definition = args.workspace / "indexed.toml"
    revision = git(args.workspace, "rev-parse", "HEAD")
    task_hash = digest(args.tasks)
    definition_hash = digest(definition)
    fixture = json.loads(args.tasks.read_bytes())
    cases = fixture["cases"]
    ids = {case["id"] for case in cases}
    if (
        fixture["schema"] != "indexed.dogfood-tasks/1"
        or not ids
        or len(ids) != len(cases)
    ):
        raise ValueError("Use a dogfood fixture with unique case IDs")
    if args.case:
        if set(args.case) - ids:
            parser.error("Requested case ID is absent from the dogfood fixture")
        cases = [case for case in cases if case["id"] in args.case]
    paths = docstores(args.workspace, args.store, revision)
    passages, corpus = load_passages(paths)
    files = corpus_files(paths)
    embeddings = [
        json.loads((path.parent.parent / "manifest.json").read_bytes())["engine"][
            "embedding"
        ]
        for path in paths.values()
    ]
    embedding_models = {item["model"] for item in embeddings}
    if len(embedding_models) != 1 or any(
        item["provider"] != "local" for item in embeddings
    ):
        raise ValueError("Dogfood collections require the same local embedding model")
    for case in cases:
        for claim in case["evidence"]:
            if not any(covers(passage, claim) for passage in passages):
                raise ValueError(
                    f"{case['id']}: rubric passage is missing for {claim['id']}"
                )
    del passages
    models = {"embedding": model_receipt(embedding_models.pop())}
    if not args.skip_rerank:
        models["cross_encoder"] = model_receipt(rerank_cfg.model)
    package = provenance(args.wheel)
    with patch("indexed.mcp.scope.get_collections_path", return_value=args.store):
        traces, rows = benchmark(args, cases, fixture["k"], paths, search_cfg)
    if (
        digest(args.tasks) != task_hash
        or digest(definition) != definition_hash
        or git(args.workspace, "rev-parse", "HEAD") != revision
        or docstores(args.workspace, args.store, revision) != paths
        or corpus_files(paths) != files
        or any(
            model_receipt(receipt["model"]) != receipt for receipt in models.values()
        )
        or provenance(args.wheel) != package
    ):
        raise ValueError("Benchmark inputs changed during measurement")
    unavailable = [
        {"id": trace["id"], "arm": name, "repeat": trace["repeat"]}
        for trace in traces
        for name, arm in trace["arms"].items()
        if ARMS[name][1]
        and not any(
            stage["ranking"]["rerank"]["applied"] for stage in arm["stages"].values()
        )
    ]
    report = {
        "schema": "indexed.dogfood-product-diagnostics/1",
        "package": package,
        "platform": platform.platform(),
        "workspace": str(args.workspace),
        "store": str(args.store),
        "revision": revision,
        "definition_sha256": definition_hash,
        "tasks_sha256": task_hash,
        "harness_sha256": {
            path.name: digest(path)
            for path in sorted(Path(__file__).parent.glob("*.py"))
        },
        "corpus": corpus,
        "corpus_files_sha256": files,
        "models": models,
        "policy": {
            "k": fixture["k"],
            "passes": args.passes,
            "seed": args.seed,
            "skip_rerank": args.skip_rerank,
            "shortlist": RERANK_CANDIDATES,
            "wide_shortlist": args.wide_shortlist,
            "evidence_mode": "lead",
            "max_response_bytes": CAP_BYTES,
            "floor": FLOOR,
            "elapsed_ms_includes_trace": True,
            "entrypoint": "installed MCP search implementation without transport",
            "search": search_cfg.model_dump(),
            "rerank": rerank_cfg.model_dump(),
            "ranking": ranking_cfg.model_dump(),
        },
        "summary": summarize(rows),
        "unavailable_neural_arms": unavailable,
        "cases": traces,
    }
    args.out.write_bytes(encoded(report) + b"\n")
    print(
        json.dumps(
            {"summary": report["summary"], "unavailable_neural_arms": unavailable},
            indent=2,
        )
    )
    return 2 if unavailable else 0


if __name__ == "__main__":
    sys.exit(main())
