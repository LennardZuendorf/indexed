#!/usr/bin/env python
"""Measure the version-literal case set on one throwaway v2 collection.

This is the reviewed way to reproduce the numbers in
``docs/spec/eval/version-literal-2026-12-16.md``. The corpus is the eight
shipped release-notes pages vendored under ``eval/versions/corpus/``; a run
builds a v2 collection from them in a temporary directory (nothing is written to
``~/.indexed``) and asks the same 24 cases (8 versions x 3 phrasings) of three
arms:

* ``dense``  — ``engine.search(..., ranking="dense")``, document order;
* ``bm25``   — a ``Bm25Index`` over the SAME scope's chunks, documents ordered by
  their best-scoring chunk;
* ``hybrid`` — ``engine.search(..., ranking="hybrid")``, the shipped default.

It NEEDS the embedding model (dense and hybrid embed the corpus and every
query), so provision it once from the local HuggingFace cache and run offline:

    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \\
      uv run python scripts/measure_version_queries.py --out /tmp/versions.json

Metrics are the eval contract's (``indexed.eval.metrics``): a document's rank is
its first position in the returned order, ``hit@k`` counts ranks at or above
``k``, MRR is the mean reciprocal rank over the whole returned order.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Tuple

from indexed.eval.metrics import (
    PRECISION,
    aggregate,
    rank_documents,
    score_case,
)

DEFAULT_CASES = Path("eval/versions/cases.json")
DEFAULT_CORPUS = Path("eval/versions/corpus")

#: The one collection this harness builds. The case set names corpus files by
#: basename, so the collection name only has to be unambiguous.
COLLECTION = "versions"

#: Arms in report order: the pre-#205 order, the lexical-only order, the default.
ARMS = ("dense", "bm25", "hybrid")

# Candidates fetched per arm. Every document must be reachable so the ranking is
# a real ordering, not an artefact of a small window.
MAX_DOCS = 10
MAX_CHUNKS = 30


def _load_cases(path: Path) -> Tuple[int, List[Dict[str, Any]]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return int(raw["k"]), list(raw["cases"])


class _FilesFactory:
    """A connector factory: one files collection over the vendored corpus."""

    def __init__(self, corpus: Path) -> None:
        self.corpus = corpus

    def __call__(self, config: Any) -> Any:
        from indexed.connectors.files.connector import FileSystemConnector

        return FileSystemConnector(path=str(self.corpus), include_patterns=["*.md"])


def _build(collections_path: Path, corpus: Path, top_k: int) -> None:
    """Create the collection through the product engine (as the eval harness does)."""
    from indexed.core import engine
    from indexed.eval.runner import RunConfig
    from indexed.eval.runtime_config import evaluation_config
    from indexed.protocols.models import SourceConfig

    configs = [
        SourceConfig(name=COLLECTION, type="localFiles", base_url_or_path=str(corpus))
    ]
    with evaluation_config(RunConfig(engine="2", top_k=top_k)):
        engine.create(
            configs,
            engine="2",
            use_cache=False,
            collections_path=str(collections_path),
            connector_factory=_FilesFactory(corpus),
        )


def _scope(
    collections_path: Path,
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """The built collection's chunks, plus the document (corpus file) of each.

    Read from the persisted docstore rather than from the markdown, so the BM25
    arm scores exactly the chunks the engine holds — the same texts the hybrid
    arm's lexical list is built from.
    """
    from llama_index.core.storage.docstore import SimpleDocumentStore

    docstore_path = collections_path / COLLECTION / "storage" / "docstore.json"
    store = SimpleDocumentStore.from_persist_path(str(docstore_path))
    chunks: Dict[str, str] = {}
    document_of: Dict[str, str] = {}
    for node_id, node in store.docs.items():
        chunks[node_id] = node.get_content()
        source_id = str((node.metadata or {}).get("source_id") or node_id)
        document_of[node_id] = Path(source_id).name
    return chunks, document_of


def _engine_ranked(query: str, *, ranking: str, collections_path: Path) -> List[str]:
    """One engine search's document order (duplicates kept; metrics collapse them)."""
    from indexed.core import engine
    from indexed.protocols.models import SourceConfig

    raw = engine.search(
        query,
        configs=[SourceConfig(name=COLLECTION, type="localFiles", base_url_or_path="")],
        max_docs=MAX_DOCS,
        max_chunks=MAX_CHUNKS,
        collections_path=str(collections_path),
        ranking=ranking,
        # Pinned, not inherited: with rerank on (and the model present) the
        # cross-encoder replaces the fused scores and the ``dense``/``hybrid``
        # labels would describe an order neither arm produced.
        rerank=False,
    )
    entry = raw[COLLECTION]
    if entry.get("error"):
        raise RuntimeError(f"{COLLECTION}: {entry['error']}")
    return [
        Path(str(result.get("path") or result.get("id") or "")).name
        for result in entry["results"]
    ]


def _bm25_ranked(query: str, index: Any, document_of: Dict[str, str]) -> List[str]:
    """Documents by their best-scoring chunk — the lexical arm's own order.

    A document has no single BM25 score (BM25 scores chunks), so ranking it by
    its best chunk is the same rule the engine groups hits with: a document is
    as good as the passage that matched it.
    """
    best: Dict[str, float] = {}
    for key, score in index.scores(query).items():
        document = document_of.get(key[1])
        if document is None:
            continue
        if score > best.get(document, -1.0):
            best[document] = score
    ordered = sorted(best.items(), key=lambda item: (-item[1], item[0]))
    return [document for document, _ in ordered]


def _measure(
    arm: str,
    k: int,
    cases: Sequence[Dict[str, Any]],
    *,
    collections_path: Path,
    document_of: Dict[str, str],
    bm25: Any,
) -> Dict[str, Any]:
    records: List[Dict[str, Any]] = []
    case_of = {case["id"]: case["version"] for case in cases}
    for case in cases:
        if arm == "bm25":
            ranked = _bm25_ranked(case["query"], bm25, document_of)
        else:
            ranked = _engine_ranked(
                case["query"], ranking=arm, collections_path=collections_path
            )
        records.append(
            score_case(
                case_id=case["id"],
                query=case["query"],
                ranked_doc_ids=ranked,
                relevant=[case["doc"]],
                k=k,
            )
        )

    def hit_at(rank_cutoff: int) -> float:
        hits = sum(
            1
            for record in records
            if record["first_relevant_rank"] is not None
            and record["first_relevant_rank"] <= rank_cutoff
        )
        return round(hits / len(records), PRECISION)

    def misses(keep: "Callable[[Any], bool]") -> List[Dict[str, Any]]:
        return [
            {
                "id": record["id"],
                "query": record["query"],
                "version": case_of[record["id"]],
                "rank": record["first_relevant_rank"],
                "top": rank_documents(record["ranked_docs"])[:k],
            }
            for record in records
            if keep(record)
        ]

    pooled = aggregate(records, k)
    return {
        "arm": arm,
        "hit@1": hit_at(1),
        "hit@5": hit_at(5),
        "mrr": pooled["mrr"],
        "cases": len(records),
        # A case that missed the headline cut-off (rank 1) and one that missed
        # the reported k are different findings: print the first, keep both.
        "not_first": misses(lambda record: record["first_relevant_rank"] != 1),
        "failing": misses(
            lambda record: (
                record["first_relevant_rank"] is None
                or record["first_relevant_rank"] > k
            )
        ),
        "records": records,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    k, cases = _load_cases(args.cases)
    from indexed.core.v2.lexical import Bm25Index

    with tempfile.TemporaryDirectory(prefix="indexed-versions-") as owned:
        collections_path = Path(owned)
        _build(collections_path, args.corpus, k)
        chunks, document_of = _scope(collections_path)
        bm25 = Bm25Index(
            {(COLLECTION, node_id): text for node_id, text in chunks.items()}
        )
        arms = [
            _measure(
                arm,
                k,
                cases,
                collections_path=collections_path,
                document_of=document_of,
                bm25=bm25,
            )
            for arm in ARMS
        ]

    report = {
        "schema": "indexed.eval.version-report.v1",
        "case_set": {"path": str(args.cases), "cases": len(cases), "k": k},
        "corpus": {
            "path": str(args.corpus),
            "documents": len(set(record["doc"] for record in cases)),
            "chunks": len(chunks),
        },
        "arms": arms,
    }

    for arm in arms:
        print(
            f"{arm['arm']:>7}  hit@1 {arm['hit@1']:.3f}  "
            f"hit@5 {arm['hit@5']:.3f}  MRR {arm['mrr']:.3f}"
        )
        for failure in arm["not_first"]:
            print(
                f"         rank {failure['rank']} {failure['id']}: "
                f"expected {failure['version']}, "
                f"first {failure['top'][0] if failure['top'] else 'nothing'}"
            )

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
