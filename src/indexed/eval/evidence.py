"""Validate the frozen evidence fixture and score delivered passages offline."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path, PurePosixPath
from statistics import fmean
from types import MappingProxyType
from typing import Any

CORPUS_SCHEMA = "indexed.eval.evidence-corpus.v1"
CASES_SCHEMA = "indexed.eval.evidence-cases.v1"
EXPECTED_OUTCOMES = {"answer", "healthy_empty", "abstained", "degraded", "unavailable"}
HEALTHY_NEGATIVES = {"healthy_empty", "abstained"}
RESULT_OUTCOMES = HEALTHY_NEGATIVES | {"results", "degraded", "unavailable", "failed"}

type DocumentKey = tuple[str, str]


class EvidenceDataError(ValueError):
    """The evidence fixture or scored observations are invalid."""


@dataclass(frozen=True)
class Document:
    sha256: str
    lines: tuple[str, ...]


@dataclass(frozen=True)
class Span:
    document: DocumentKey
    first: int
    last: int


@dataclass(frozen=True)
class Claim:
    id: str
    bundles: tuple[tuple[Span, ...], ...]


@dataclass(frozen=True)
class Case:
    id: str
    query: str
    family: str
    split: str | None
    outcome: str
    documents: frozenset[DocumentKey]
    distractors: frozenset[DocumentKey]
    claims: tuple[Claim, ...]


@dataclass(frozen=True)
class EvidenceFixture:
    corpus_id: str
    tree_sha256: str
    manifest_sha256: str
    cases_sha256: str
    k: int
    abstention_floor: float
    documents: Mapping[DocumentKey, Document]
    cases: tuple[Case, ...]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise EvidenceDataError(message)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_text(raw: bytes, label: str) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise EvidenceDataError(f"{label}: invalid UTF-8") from error
    _require(
        text.endswith("\n") and "\r" not in text and not text.startswith("\ufeff"),
        f"{label}: expected UTF-8 text with canonical LF line endings",
    )
    return text


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EvidenceDataError(f"{label}: expected an object")
    return value


def _list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise EvidenceDataError(f"{label}: expected an array")
    return value


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EvidenceDataError(f"{label}: expected a nonblank string")
    return value


def _read_json(path: Path) -> tuple[dict[str, Any], str]:
    if path.is_symlink() or not path.is_file():
        raise EvidenceDataError(f"{path}: expected a regular file")
    try:
        raw = path.read_bytes()
        value = json.loads(
            _canonical_text(raw, str(path)), object_pairs_hook=_unique_pairs
        )
    except (OSError, json.JSONDecodeError) as error:
        raise EvidenceDataError(f"{path}: cannot read JSON") from error
    return _object(value, str(path)), _sha(raw)


def _key(value: Any) -> DocumentKey:
    row = _object(value, "document")
    return _string(row.get("collection"), "collection"), _string(
        row.get("document_id"), "document_id"
    )


def _corpus_path(value: Any) -> str:
    path = _string(value, "corpus path")
    pure = PurePosixPath(path)
    _require(
        not pure.is_absolute()
        and pure.as_posix() == path
        and bool(pure.parts)
        and ".." not in pure.parts
        and "\\" not in path
        and all(ord(character) >= 32 for character in path),
        f"invalid corpus path: {path!r}",
    )
    return path


def _load_corpus(root: Path, manifest: dict[str, Any]) -> dict[DocumentKey, Document]:
    _require(root.is_dir() and not root.is_symlink(), "invalid corpus root")
    inventory = set()
    for path in root.rglob("*"):
        _require(not path.is_symlink(), f"corpus symlink: {path}")
        if path.is_dir():
            continue
        _require(path.is_file(), f"corpus entry is not a regular file: {path}")
        inventory.add(path.relative_to(root).as_posix())
    documents = {}
    hashes = {}
    for value in _list(manifest.get("files"), "manifest files"):
        record = _object(value, "manifest file")
        path = _corpus_path(record.get("path"))
        key = _key(record)
        _require(path not in hashes and key not in documents, "duplicate corpus entry")
        _require(path in inventory, f"missing corpus file: {path}")
        try:
            raw = (root / path).read_bytes()
        except OSError as error:
            raise EvidenceDataError(f"unreadable corpus file: {path}") from error
        digest = _sha(raw)
        size = record.get("bytes")
        _require(
            record.get("sha256") == digest and type(size) is int and size == len(raw),
            f"corpus file hash or size drift: {path}",
        )
        lines = _canonical_text(raw, path).split("\n")[:-1]
        documents[key] = Document(digest, tuple(line + "\n" for line in lines))
        hashes[path] = digest
    _require(bool(hashes) and inventory == hashes.keys(), "corpus inventory mismatch")
    tree = "".join(f"{digest}  {path}\n" for path, digest in sorted(hashes.items()))
    _require(
        manifest.get("tree_sha256") == _sha(tree.encode()), "corpus tree hash drift"
    )
    return documents


def _read_span(
    row: dict[str, Any], documents: Mapping[DocumentKey, Document]
) -> tuple[Span, str]:
    key = _key(row)
    document = documents.get(key)
    first, last = row.get("start_line"), row.get("end_line")
    if (
        document is None
        or row.get("source_content_sha256") != document.sha256
        or type(first) is not int
        or type(last) is not int
        or not 1 <= first <= last <= len(document.lines)
    ):
        raise EvidenceDataError(f"invalid source identity, hash or span: {key}")
    text = "".join(document.lines[first - 1 : last])
    _require(bool(text.strip()), f"blank evidence span: {key}")
    return Span(key, first, last), text


def _read_cases(
    payload: dict[str, Any], documents: Mapping[DocumentKey, Document]
) -> tuple[Case, ...]:
    cases = []
    case_ids = set()
    for value in _list(payload.get("cases"), "cases"):
        row = _object(value, "case")
        case_id = _string(row.get("id"), "case id")
        _require(case_id not in case_ids, f"duplicate case: {case_id}")
        case_ids.add(case_id)
        outcome = _string(row.get("expected_outcome"), "expected outcome")
        _require(outcome in EXPECTED_OUTCOMES, f"{case_id}: invalid expected outcome")
        split = row.get("split")
        _require(
            "split" not in row or split in ("calibration", "holdout"),
            f"{case_id}: invalid split",
        )
        gold = [
            _key(value)
            for value in _list(row.get("required_documents"), "required documents")
        ]
        distractors = [
            _key(value) for value in _list(row.get("distractors"), "distractors")
        ]
        _require(
            len(set(gold + distractors)) == len(gold) + len(distractors)
            and all(key in documents for key in gold + distractors),
            f"{case_id}: duplicate or unknown judged document",
        )
        claims = []
        claim_ids = set()
        for value in _list(row.get("claims"), "claims"):
            claim = _object(value, "claim")
            claim_id = _string(claim.get("id"), "claim id")
            _require(
                claim_id not in claim_ids, f"{case_id}: duplicate claim: {claim_id}"
            )
            claim_ids.add(claim_id)
            bundles = []
            for bundle in _list(claim.get("bundles"), "bundles"):
                spans = tuple(
                    _read_span(_object(anchor, "claim span"), documents)[0]
                    for anchor in _list(bundle, "bundle")
                )
                _require(bool(spans), f"{case_id}: empty claim bundle")
                _require(
                    all(span.document in gold for span in spans),
                    f"{case_id}: claim span must reference a required document",
                )
                bundles.append(spans)
            _require(bool(bundles), f"{case_id}: empty claim")
            claims.append(Claim(claim_id, tuple(bundles)))
        _require(
            bool(gold) == bool(claims) == (outcome == "answer"),
            f"{case_id}: claims and required documents must agree with expected outcome",
        )
        cases.append(
            Case(
                case_id,
                _string(row.get("query"), "query"),
                _string(row.get("family"), "family"),
                split,
                outcome,
                frozenset(gold),
                frozenset(distractors),
                tuple(claims),
            )
        )
    _require(bool(cases), "empty case set")
    return tuple(cases)


def load_evidence_fixture(
    root: Path, manifest_path: Path, cases_path: Path
) -> EvidenceFixture:
    """Load exact fixture bytes and validate every judged source and span."""
    manifest, manifest_sha = _read_json(manifest_path)
    cases, cases_sha = _read_json(cases_path)
    _require(manifest.get("schema") == CORPUS_SCHEMA, "unexpected manifest schema")
    _require(cases.get("schema") == CASES_SCHEMA, "unexpected cases schema")
    corpus_id = _string(manifest.get("corpus_id"), "corpus id")
    tree_sha = _string(manifest.get("tree_sha256"), "tree hash")
    _require(
        cases.get("corpus_id") == corpus_id and cases.get("tree_sha256") == tree_sha,
        "cases refer to a different corpus",
    )
    k, floor = cases.get("k"), cases.get("abstention_floor")
    if type(k) is not int or k < 1:
        raise EvidenceDataError("k must be a positive integer")
    if (
        isinstance(floor, bool)
        or not isinstance(floor, (int, float))
        or not 0 <= floor <= 1
    ):
        raise EvidenceDataError("invalid abstention floor")
    documents = _load_corpus(root, manifest)
    return EvidenceFixture(
        corpus_id,
        tree_sha,
        manifest_sha,
        cases_sha,
        k,
        floor,
        MappingProxyType(documents),
        _read_cases(cases, documents),
    )


def select_evidence_cases(fixture: EvidenceFixture, split: str) -> EvidenceFixture:
    """Select a judged split while preserving the original fixture identity."""
    _require(split in ("calibration", "holdout"), f"unknown evidence split: {split!r}")
    cases = tuple(case for case in fixture.cases if case.split == split)
    _require(bool(cases), f"empty evidence split: {split}")
    return replace(fixture, cases=cases)


def _score_case(
    fixture: EvidenceFixture, case: Case, row: dict[str, Any]
) -> dict[str, Any]:
    outcome = _string(row.get("outcome"), "observation outcome")
    _require(outcome in RESULT_OUTCOMES, f"{case.id}: invalid observation outcome")
    ranked = [
        _key(value) for value in _list(row.get("ranked_documents"), "ranked documents")
    ]
    _require(
        len(set(ranked)) == len(ranked)
        and all(key in fixture.documents for key in ranked),
        f"{case.id}: duplicate or unknown ranked document",
    )
    if outcome in HEALTHY_NEGATIVES or outcome in {"unavailable", "failed"}:
        _require(not ranked, f"{case.id}: outcome cannot carry results")
    if outcome == "results":
        _require(bool(ranked), f"{case.id}: results outcome requires ranked documents")
    top = set(ranked[: fixture.k])
    coverage: defaultdict[DocumentKey, set[int]] = defaultdict(set)
    unverified = 0
    for value in _list(row.get("passages"), "passages"):
        passage = _object(value, "passage")
        verified = passage.get("verified")
        _require(
            type(verified) is bool, f"{case.id}: passage must declare verification"
        )
        key = _key(passage)
        _require(key in ranked, f"{case.id}: passage is outside the ranked documents")
        if not verified:
            unverified += 1
            continue
        span, text = _read_span(passage, fixture.documents)
        _require(
            passage.get("text") == text, f"{case.id}: verified passage text mismatch"
        )
        if key in top:
            coverage[key].update(range(span.first, span.last + 1))

    supported = []
    claim_span_recall: dict[str, float] = {}
    required_spans: set[Span] = set()
    covered_spans: set[Span] = set()
    for claim in case.claims:
        bundles = [set(bundle) for bundle in claim.bundles]
        covered = {
            span
            for bundle in bundles
            for span in bundle
            if coverage[span.document].issuperset(range(span.first, span.last + 1))
        }
        best = max(
            bundles, key=lambda bundle: Fraction(len(bundle & covered), len(bundle))
        )
        required_spans.update(best)
        covered_spans.update(best & covered)
        claim_span_recall[claim.id] = len(best & covered) / len(best)
        if best <= covered:
            supported.append(claim.id)
    expected = "results" if case.outcome == "answer" else case.outcome
    healthy = outcome in HEALTHY_NEGATIVES or outcome == "results"
    return {
        "case_id": case.id,
        "family": case.family,
        "split": case.split,
        "expected_outcome": case.outcome,
        "outcome": outcome,
        "outcome_matches": outcome == expected,
        "healthy": healthy,
        "gold_documents_found": len(top & case.documents),
        "gold_documents_required": len(case.documents),
        "supported_claims": supported,
        "claim_span_recall": claim_span_recall,
        "spans_required": len(required_spans),
        "spans_found": len(covered_spans),
        "claims_required": len(case.claims),
        "complete": len(supported) == len(case.claims)
        if healthy and case.claims
        else None,
        "unverified_passages": unverified,
        "unexpected_referral": case.outcome in HEALTHY_NEGATIVES and bool(ranked),
        "distractor_exposed": bool(top & case.distractors),
    }


def score_evidence(
    fixture: EvidenceFixture, observations: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """Score one complete set of observations for a single arm and repeat."""
    rows = {}
    for value in observations:
        row = _object(value, "observation")
        case_id = _string(row.get("case_id"), "observation case id")
        _require(case_id not in rows, f"duplicate observation: {case_id}")
        rows[case_id] = row
    case_ids = {case.id for case in fixture.cases}
    _require(rows.keys() == case_ids, "missing or unexpected observation case IDs")
    scored = [_score_case(fixture, case, rows[case.id]) for case in fixture.cases]
    positives = [
        row for row in scored if row["healthy"] and row["expected_outcome"] == "answer"
    ]
    negatives = [
        row
        for row in scored
        if row["healthy"] and row["expected_outcome"] in HEALTHY_NEGATIVES
    ]
    claims = sum(row["claims_required"] for row in positives)
    gold = sum(row["gold_documents_required"] for row in positives)
    return {
        "corpus_id": fixture.corpus_id,
        "tree_sha256": fixture.tree_sha256,
        "manifest_sha256": fixture.manifest_sha256,
        "cases_sha256": fixture.cases_sha256,
        "k": fixture.k,
        "abstention_floor": fixture.abstention_floor,
        "cases": scored,
        "summary": {
            "healthy_answerable_cases": len(positives),
            "healthy_negative_cases": len(negatives),
            "unhealthy_cases": sum(not row["healthy"] for row in scored),
            "complete_tasks": sum(row["complete"] is True for row in positives),
            "claim_recall": sum(len(row["supported_claims"]) for row in positives)
            / claims
            if claims
            else None,
            "span_recall": fmean(
                fraction
                for row in positives
                for fraction in row["claim_span_recall"].values()
            )
            if claims
            else None,
            "document_recall": sum(row["gold_documents_found"] for row in positives)
            / gold
            if gold
            else None,
            "unexpected_referrals": sum(
                row["unexpected_referral"] for row in negatives
            ),
            "distractor_exposures": sum(row["distractor_exposed"] for row in negatives),
            "matched_negative_outcomes": sum(
                row["outcome_matches"] for row in negatives
            ),
        },
    }
