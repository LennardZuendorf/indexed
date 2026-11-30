"""Held-out M2 golden set: pinned judgments, corpus identity, report matrix.

The corpus is committed: recorded GitHub issue fixtures (REST issue+comments
shape), a Markdown wiki and source files. No test calls the GitHub API; the
fixture reader serves the recorded JSON and the real
``GitHubDocumentConverter`` chunks it exactly as the product does.

This module owns the data contract and the arithmetic. ``mixed_scope`` builds
and queries the three-collection scope through ``indexed.core.engine``;
``mixed_run`` measures the variants. Keeping the split means a report can be
recomputed from saved observations without importing the engine.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

SOURCE_TYPES = ("issues", "wiki", "code")
VARIANTS = ("dense", "dense+rerank", "hybrid", "hybrid+rerank")

#: The variants that existed when ``docs/spec/eval/m2-baseline.md`` was frozen —
#: the number #205 has to beat. Kept as a named slice so the baseline stays
#: reproducible with the harness it was measured on.
BASELINE_VARIANTS = VARIANTS[:2]

#: (ranking mode, rerank) each variant asks the engine for.
VARIANT_RANKING = {
    "dense": ("dense", False),
    "dense+rerank": ("dense", True),
    "hybrid": ("hybrid", False),
    "hybrid+rerank": ("hybrid", True),
}

#: How much of a case's cross-source top-10 one source type may own on average.
#: Three sources share an even 0.33; two times the even share is the point at
#: which the "one cross-source order" claim stops being true.
SOURCE_SHARE_CEILING = 0.60

COLLECTIONS = {"issues": "m2-issues", "wiki": "m2-wiki", "code": "m2-code"}
SOURCE_OF_COLLECTION = {value: key for key, value in COLLECTIONS.items()}

CASES_SCHEMA = "indexed.eval.mixed-cases.v1"
CORPUS_SCHEMA = "indexed.eval.mixed-corpus.v1"


class MixedDataError(ValueError):
    """A pinned M2 artifact is missing, malformed, or has drifted."""


class PartialMatrixError(ValueError):
    """A (variant, source) cell has no measurement; a hole is not a result."""


class SourceBiasError(MixedDataError):
    """A variant's top-10 is owned by one source type; fusion has not merged."""


@dataclass(frozen=True)
class GoldenCase:
    """One judged query and the documents that answer it (none if unanswerable)."""

    id: str
    query: str
    source: str
    relevant: List[str] = field(default_factory=list)
    distractors: List[str] = field(default_factory=list)
    kind: str = "semantic"
    exact_identifier: bool = False
    provenance: str = ""
    rationale: str = ""
    answered_by: str = ""

    @property
    def answerable(self) -> bool:
        return bool(self.relevant)


@dataclass(frozen=True)
class GoldenSet:
    """The frozen judgments plus the hash that pins them."""

    schema: str
    corpus_id: str
    k: int
    abstention_floor: float
    cases: List[GoldenCase]
    sha256: str


@dataclass(frozen=True)
class MixedCorpus:
    """The pinned corpus identity: per-file hashes and the tree hash."""

    corpus_id: str
    tree_sha256: str
    files: List[Dict[str, Any]]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise MixedDataError(message)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def load_golden_set(path: Path) -> GoldenSet:
    """Load and validate the frozen M2 judgments."""
    path = Path(path)
    if not path.is_file():
        raise MixedDataError(f"golden set not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MixedDataError(f"{path}: cannot read JSON: {exc}") from exc
    _require(isinstance(raw, dict), f"{path}: top level must be an object")
    _require(raw.get("schema") == CASES_SCHEMA, f"{path}: unexpected schema")
    _require(_text(raw.get("corpus_id")), f"{path}: missing corpus_id")
    floor = raw.get("abstention_floor")
    _require(
        isinstance(floor, (int, float))
        and not isinstance(floor, bool)
        and 0 < floor < 1,
        f"{path}: abstention_floor must be a number in (0, 1)",
    )
    k = raw.get("k")
    _require(type(k) is int and k > 0, f"{path}: missing k")
    entries = raw.get("cases")
    _require(
        isinstance(entries, list) and len(entries) >= 24,
        f"{path}: a golden set needs >= 24 cases",
    )

    cases: List[GoldenCase] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        where = f"{path}: cases[{index}]"
        _require(isinstance(entry, dict), f"{where}: must be an object")
        case_id = entry.get("id")
        _require(
            _text(case_id) and case_id not in seen, f"{where}: bad or duplicate id"
        )
        seen.add(case_id)
        _require(_text(entry.get("query")), f"{where}: missing query")
        _require(entry.get("source") in SOURCE_TYPES, f"{where}: bad source")
        relevant = entry.get("relevant", [])
        distractors = entry.get("distractors", [])
        _require(
            isinstance(relevant, list)
            and isinstance(distractors, list)
            and all(_text(item) for item in relevant + distractors),
            f"{where}: relevant/distractors must be string lists",
        )
        _require(
            bool(relevant) or bool(distractors),
            f"{where}: an unanswerable case needs a distractor",
        )
        _require(
            not set(relevant) & set(distractors),
            f"{where}: a document cannot be both answer and distractor",
        )
        cases.append(
            GoldenCase(
                id=case_id,
                query=entry["query"],
                source=entry["source"],
                relevant=list(relevant),
                distractors=list(distractors),
                kind=entry.get("kind", "semantic"),
                exact_identifier=bool(entry.get("exact_identifier", False)),
                provenance=entry.get("provenance", ""),
                rationale=entry.get("rationale", ""),
                answered_by=entry.get("answered_by", ""),
            )
        )
    return GoldenSet(
        schema=CASES_SCHEMA,
        corpus_id=raw["corpus_id"],
        k=k,
        abstention_floor=float(floor),
        cases=cases,
        sha256=_sha256_file(path),
    )


def load_mixed_corpus(corpus_dir: Path, manifest_path: Path) -> MixedCorpus:
    """Hash every corpus file and refuse drift against the committed manifest."""
    corpus_dir, manifest_path = Path(corpus_dir), Path(manifest_path)
    _require(corpus_dir.is_dir(), f"corpus directory not found: {corpus_dir}")
    _require(manifest_path.is_file(), f"corpus manifest not found: {manifest_path}")
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    _require(raw.get("schema") == CORPUS_SCHEMA, f"{manifest_path}: unexpected schema")
    entries = raw.get("files")
    _require(isinstance(entries, list) and entries, f"{manifest_path}: missing files")

    pinned: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        path = entry.get("path")
        _require(_text(path) and path not in pinned, f"{manifest_path}: bad path")
        _require(entry.get("source_type") in SOURCE_TYPES, f"{manifest_path}: bad type")
        _require(_text(entry.get("doc_id")), f"{manifest_path}: missing doc_id")
        pinned[path] = entry

    on_disk = {
        path.relative_to(corpus_dir).as_posix()
        for path in corpus_dir.rglob("*")
        if path.is_file()
    }
    extra = sorted(on_disk - set(pinned))
    missing = sorted(set(pinned) - on_disk)
    _require(not extra, f"corpus holds files the manifest does not pin: {extra}")
    _require(not missing, f"pinned corpus files are missing: {missing}")

    files: List[Dict[str, Any]] = []
    lines: List[str] = []
    for rel, entry in pinned.items():
        path = corpus_dir / rel
        actual = _sha256_file(path)
        _require(
            actual == entry.get("sha256"),
            f"pinned corpus drift: {rel} is {actual}, "
            f"manifest says {entry.get('sha256')}",
        )
        files.append({**entry, "sha256": actual, "bytes": path.stat().st_size})
        lines.append(f"{actual}  {rel}\n")
    tree = hashlib.sha256("".join(sorted(lines)).encode("utf-8")).hexdigest()
    _require(tree == raw.get("tree_sha256"), f"{manifest_path}: tree_sha256 drift")
    return MixedCorpus(corpus_id=raw["corpus_id"], tree_sha256=tree, files=files)


def document_key(collection: str, doc_id: str) -> str:
    """Canonical judgment key for a payload document id.

    Issue ids already are ``owner/repo#N``. Files are keyed ``<source>/<path>``
    relative to their source root, so the corpus can move without invalidating
    a judgment.
    """
    source = SOURCE_OF_COLLECTION.get(collection, collection)
    if source == "issues":
        return doc_id
    text = doc_id
    marker = f"/{source}/"
    if marker in text:
        text = text.split(marker, 1)[1]
    if text.startswith(f"{source}/"):
        return text
    return f"{source}/{text}"


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile: the smallest value at or above ``q`` of the sample."""
    _require(bool(values), "percentile of an empty sample")
    _require(0 < q <= 1, f"percentile q must be in (0, 1], got {q}")
    ordered = sorted(float(value) for value in values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * q) - 1))
    return ordered[index]


def build_matrix(
    observations: Iterable[Dict[str, Any]],
    *,
    variants: Sequence[str] = VARIANTS,
    sources: Sequence[str] = SOURCE_TYPES,
) -> List[Dict[str, Any]]:
    """One row per (variant, source); refuse a missing, duplicate or extra cell."""
    grouped: Dict[tuple[str, str], List[Dict[str, Any]]] = {}
    allowed = {(variant, source) for variant in variants for source in sources}
    for observation in observations:
        key = (str(observation.get("variant")), str(observation.get("source")))
        if key not in allowed:
            raise PartialMatrixError(f"unexpected matrix cell: {key[0]}/{key[1]}")
        grouped.setdefault(key, []).append(observation)

    missing = [
        f"{variant}/{source}"
        for variant in variants
        for source in sources
        if not grouped.get((variant, source))
    ]
    if missing:
        raise PartialMatrixError(f"missing matrix rows: {', '.join(missing)}")

    rows: List[Dict[str, Any]] = []
    for variant in variants:
        for source in sources:
            cells = grouped[(variant, source)]
            scored = [cell for cell in cells if cell["scored"]]
            rows.append(
                {
                    "variant": variant,
                    "source": source,
                    "cases": len(cells),
                    "answerable": len(scored),
                    "hit_rate": (
                        sum(1 for cell in scored if cell.get("hit")) / len(scored)
                        if scored
                        else None
                    ),
                    "mrr": (
                        sum(cell["reciprocal_rank"] for cell in scored) / len(scored)
                        if scored
                        else None
                    ),
                    "unanswerable_leaks": sum(1 for cell in cells if cell["leaked"]),
                    "latency_p50_ms": percentile(
                        [cell["elapsed_ms"] for cell in cells], 0.5
                    ),
                    "latency_p95_ms": percentile(
                        [cell["elapsed_ms"] for cell in cells], 0.95
                    ),
                }
            )
    return rows


def case_observation(
    case: GoldenCase,
    payload: Dict[str, Any],
    *,
    variant: str,
    k: int,
    elapsed_ms: float,
) -> Dict[str, Any]:
    """One case's scored evidence: the ranked keys the payload actually produced.

    Lives next to the matrix arithmetic (not in the runner) so a test can score a
    single variant with exactly the rules the report used.
    """
    ranked = [
        document_key(document["collection"], document["id"])
        for document in payload["documents"]
    ]
    rank = next(
        (
            position
            for position, key in enumerate(ranked, start=1)
            if key in case.relevant
        ),
        None,
    )
    answerable = case.answerable
    return {
        "case_id": case.id,
        "variant": variant,
        "source": case.source,
        "query": case.query,
        "relevant": case.relevant,
        "distractors": case.distractors,
        "ranked_docs": ranked,
        "first_relevant_rank": rank,
        "scored": answerable,
        "hit": bool(answerable and rank is not None and rank <= k),
        "reciprocal_rank": 0.0 if rank is None else round(1.0 / rank, 6),
        "leaked": bool(not answerable and ranked),
        "abstained": bool(payload.get("abstained")),
        "elapsed_ms": round(elapsed_ms, 3),
        "sources_ok": all(
            source.get("status") == "ok" for source in payload.get("sources", [])
        ),
    }


def attribution_shares(
    observations: Iterable[Dict[str, Any]],
    *,
    top: int = 10,
    variants: Sequence[str] = VARIANTS,
    sources: Sequence[str] = SOURCE_TYPES,
) -> List[Dict[str, Any]]:
    """Mean per-source share of each case's cross-source top-``top`` list.

    The share is measured on the UNFILTERED three-source list a user sees, not
    on a case's attribution slice: the question is whether one source type owns
    the order the product returns. One row per (variant, source).
    """
    grouped: Dict[tuple[str, str], List[float]] = {}
    for observation in observations:
        variant = str(observation.get("variant"))
        if variant not in variants:
            continue
        window = [
            SOURCE_OF_COLLECTION.get(str(name), str(name))
            for name in observation.get("top_sources", [])[:top]
        ]
        for source in sources:
            grouped.setdefault((variant, source), []).append(
                (window.count(source) / len(window)) if window else 0.0
            )

    missing = [
        f"{variant}/{source}"
        for variant in variants
        for source in sources
        if not grouped.get((variant, source))
    ]
    if missing:
        raise PartialMatrixError(f"missing attribution rows: {', '.join(missing)}")

    rows: List[Dict[str, Any]] = []
    for variant in variants:
        for source in sources:
            shares = grouped[(variant, source)]
            rows.append(
                {
                    "variant": variant,
                    "source": source,
                    "cases": len(shares),
                    "top10_share": round(sum(shares) / len(shares), 4),
                    "max_case_share": round(max(shares), 4),
                }
            )
    return rows


def assert_source_shares_within_ceiling(
    shares: Iterable[Dict[str, Any]], *, ceiling: float = SOURCE_SHARE_CEILING
) -> None:
    """Refuse a report in which one source owns more than ``ceiling`` of the top-10.

    A fusion that buries code under issue text has not merged anything, so this
    is a gate on publishing the matrix, not a footnote next to it.
    """
    over = [row for row in shares if float(row.get("top10_share") or 0.0) > ceiling]
    if over:
        detail = ", ".join(
            f"{row['variant']}/{row['source']}={row['top10_share']:.3f}" for row in over
        )
        raise SourceBiasError(
            f"top-10 source share above the {ceiling:.2f} ceiling: {detail}"
        )
