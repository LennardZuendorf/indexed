"""Verify installed search captures against the frozen evidence source bytes."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any

from indexed.eval.evidence import (
    Document,
    DocumentKey,
    EvidenceDataError,
    EvidenceFixture,
    load_evidence_fixture,
    score_evidence,
    select_evidence_cases,
)
from indexed.protocols.reference import decode_reference

if TYPE_CHECKING:
    from tokenizers import Tokenizer

CAPTURE_SCHEMA = "indexed.eval.packaged-evidence/1"
REPORT_SCHEMA = "indexed.eval.packaged-evidence-comparison/1"


def load_wire_tokenizer(path: str | Path) -> Tokenizer:
    """Use the pinned vocabulary to count the entire serialized response."""
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(path))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer


@dataclass(frozen=True)
class SourcePart:
    url: str
    start: int
    end: int
    comment: bool = False


@dataclass(frozen=True)
class AttestedSource:
    document: Document
    path: Path | None = None
    parts: tuple[SourcePart, ...] = ()
    chunks: Mapping[int, tuple[str | None, str]] | None = None


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise EvidenceDataError(message)


def _parts(rows: Sequence[dict[str, Any]]) -> tuple[SourcePart, ...]:
    return tuple(
        SourcePart(row["url"], row["start_line"], row["end_line"], "id" in row)
        for row in rows
    )


def _verified_expansion(
    document: Mapping[str, Any], hit: Mapping[str, Any], expansion: Mapping[str, Any]
) -> bool:
    key = document["collection"], document["id"]
    try:
        reference = decode_reference(hit.get("ref"))
    except ValueError:
        return False
    if expansion.get("schema") != "indexed.expand/1" or not expansion.get(
        "anchor", {}
    ).get("returned"):
        return False
    identity = expansion.get("reference", {})
    if (
        (reference.collection, reference.document_id) != key
        or (identity.get("collection"), identity.get("document_id")) != key
        or identity.get("generation") != reference.generation
        or identity.get("digest") != reference.digest
        or identity.get("chunk") != reference.chunk
        or hit.get("chunk") != reference.chunk
    ):
        return False
    anchors = [
        chunk for chunk in expansion.get("chunks", []) if chunk.get("role") == "match"
    ]
    if len(anchors) != 1:
        return False
    anchor = anchors[0]
    locator = dict(anchor.get("locator", {}))
    if locator.get("path") == document.get("path") and "path" not in hit.get(
        "locator", {}
    ):
        locator.pop("path", None)
    return locator == hit.get("locator") and all(
        anchor.get(name) == hit.get(name) for name in ("chunk", "text")
    )


def _matches_within(
    lines: Sequence[str], text: str, first: int, last: int
) -> list[tuple[int, int]]:
    if not text.strip():
        return []
    rows = tuple(line + "\n" for line in text.removesuffix("\n").split("\n"))
    return [
        (start, start + len(rows) - 1)
        for start in range(first, last - len(rows) + 2)
        if rows == tuple(lines[start - 1 : start + len(rows) - 1])
    ]


def _paragraph_matches(
    lines: Sequence[str], text: str, first: int, last: int
) -> list[tuple[int, int]]:
    """Align Docling's rendered paragraph with whole physical Markdown lines."""
    if "\n" in text.removesuffix("\n"):
        return []
    text = text.removesuffix("\n")
    matches = []
    for start in range(first, last):
        rendered = ""
        for end in range(start, last + 1):
            line = lines[end - 1].removesuffix("\n")
            if (
                not line
                or line.strip() != line
                or line.startswith(("#", "- ", "* ", "|", "```"))
            ):
                break
            rendered = f"{rendered} {line}" if rendered else line
            if not text.startswith(rendered):
                break
            if rendered == text:
                if end > start:
                    matches.append((start, end))
                break
    return matches


def prove_passage(
    source: AttestedSource,
    document: Mapping[str, Any],
    hit: Mapping[str, Any],
    expansion: Mapping[str, Any],
) -> dict[str, Any]:
    """Prove inclusive source lines for delivered text, retaining every failure."""
    key = document["collection"], document["id"]
    locator = hit.get("locator", {})
    row: dict[str, Any] = {
        "collection": key[0],
        "document_id": key[1],
        "verified": False,
        "locator": locator,
        "ref": hit.get("ref"),
        "delivered_text": hit.get("text"),
    }
    if not _verified_expansion(document, hit, expansion):
        return {**row, "reason": "citation-unverified"}
    lines = source.document.lines
    first, last = 1, len(lines)
    kind = locator.get("kind")
    part = None
    if source.path is not None:
        if document.get("path") != str(source.path):
            return {**row, "reason": "file-path-unverified"}
        if kind == "line_span" and locator.get("path", document.get("path")) not in {
            str(source.path),
            key[1],
            source.path.name,
        }:
            return {**row, "reason": "locator-path-unverified"}
    if source.parts:
        issue_url = next(part.url for part in source.parts if not part.comment)
        part = next(
            (
                part
                for part in source.parts
                if part.url == hit.get("url", document.get("url"))
            ),
            None,
        )
        if document.get("url") != issue_url or part is None or hit.get("chunk") == 0:
            return {**row, "reason": "source-part-unverified"}
        if source.chunks is not None:
            expected = (part.url, expansion["reference"]["digest"])
            if source.chunks.get(hit.get("chunk")) != expected:
                return {**row, "reason": "source-part-unverified"}
        first, last = part.start, part.end
        row["source_part_url"] = part.url

    text = hit["text"]
    if part is not None and part.comment:
        label = lines[first - 1]
        if (
            label.startswith("Comment by ")
            and text.startswith(label)
            and not text.startswith(label + "\n")
        ):
            text = text.removeprefix(label)
    if kind == "line_span":
        start, end = locator.get("start_line"), locator.get("end_line")
        if (
            type(start) is not int
            or type(end) is not int
            or not first <= start <= end <= last
        ):
            return {**row, "reason": "locator-span-unverified"}
        matches = _matches_within(lines, text, start, end)
        if matches != [(start, end)]:
            return {**row, "reason": "locator-text-mismatch"}
    elif kind in {"headings", "document"}:
        headings = locator.get("headings", [])
        if kind == "headings" and headings:
            text = text.removeprefix(" > ".join(headings) + "\n")
        matches = _matches_within(lines, text, first, last)
        if source.path is not None and source.path.suffix == ".md":
            for match in _paragraph_matches(lines, text, first, last):
                if match not in matches:
                    matches.append(match)
    else:
        return {**row, "reason": "unsupported-locator"}

    if len(matches) != 1:
        return {
            **row,
            "reason": "ambiguous-text" if matches else "no-exact-line-match",
            "candidate_intervals": matches,
        }
    start, end = matches[0]
    return {
        **row,
        "verified": True,
        "source_content_sha256": source.document.sha256,
        "start_line": start,
        "end_line": end,
        "text": "".join(lines[start - 1 : end]),
    }


def _outcome(result: Mapping[str, Any]) -> str:
    if result.get("schema") != "indexed.search/1":
        return "failed"
    states = {source["status"] for source in result["sources"]}
    if states - {"ok", "empty"}:
        return "degraded" if states & {"ok", "empty"} else "unavailable"
    if result["documents"]:
        return "results"
    return "abstained" if result.get("abstained") else "healthy_empty"


def observation(
    case_id: str,
    result: Mapping[str, Any],
    sources: Mapping[DocumentKey, AttestedSource],
    expansions: Mapping[str, Any],
) -> dict[str, Any]:
    """Project one surface response without awarding credit for expanded context."""
    ranked = []
    passages = []
    for document in result.get("documents", []):
        key = document["collection"], document["id"]
        _require(key in sources, f"{case_id}: unrecognized source {key}")
        ranked.append({"collection": key[0], "document_id": key[1]})
        for hit in (*document["hits"], *document.get("supporting_passages", [])):
            passages.append(
                prove_passage(
                    sources[key], document, hit, expansions.get(hit.get("ref"), {})
                )
            )
    return {
        "case_id": case_id,
        "outcome": _outcome(result),
        "ranked_documents": ranked,
        "passages": passages,
    }


def _read(path: Path) -> Any:
    return json.loads(path.read_bytes())


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _attest_sources(
    root: Path, fixture: EvidenceFixture, capture: dict[str, Any]
) -> dict[DocumentKey, AttestedSource]:
    manifest = _read(root / "corpus.json")
    provenance = _read(root / "recordings/provenance.json")
    provider = capture["provenance"]["provider"]
    _require(
        provider["provenance_sha256"] == _digest(root / "recordings/provenance.json")
        and provider["recording_sha256"]
        == provenance["sha256"]
        == _digest(root / "recordings/github.json"),
        "recorded document identity drift",
    )
    checkout = Path(capture["provenance"]["checkout"])
    recorded = {row["path"]: row for row in provider["documents"]}
    materialized = {row["path"]: row for row in capture["checkout"]["attested_files"]}
    _require(
        recorded.keys() == provenance["parts"].keys()
        and len(recorded) == len(provider["documents"])
        and len(materialized) == len(capture["checkout"]["attested_files"])
        and recorded.keys().isdisjoint(materialized)
        and recorded.keys() | materialized.keys()
        == {row["path"] for row in manifest["files"]},
        "source attestation inventory mismatch",
    )
    sources = {}
    for row in manifest["files"]:
        key = row["collection"], row["document_id"]
        document = fixture.documents[key]
        name = row["path"]
        if name in recorded:
            parts = provenance["parts"][name]
            actual = recorded[name]
            _require(
                {field: value for field, value in actual.items() if field != "chunks"}
                == {**row, "parts": parts},
                f"issue part drift: {key}",
            )
            chunks = actual["chunks"]
            urls = {part["url"] for part in parts}
            _require(
                bool(chunks)
                and {chunk["part_url"] for chunk in chunks[1:]} == urls
                and chunks[0]["part_url"] is None
                and all(
                    chunk["number"] == index and len(chunk["raw_sha256"]) == 64
                    for index, chunk in enumerate(chunks)
                ),
                f"invalid issue chunk attestation: {key}",
            )
            bindings = {
                chunk["number"]: (chunk["part_url"], chunk["raw_sha256"][:16])
                for chunk in chunks
            }
            sources[key] = AttestedSource(
                document, parts=_parts(parts), chunks=bindings
            )
        else:
            path = checkout / name
            _require(
                materialized[name] == {**row, "materialized_path": str(path)},
                f"file identity drift: {key}",
            )
            sources[key] = AttestedSource(document, path=path)
    return sources


def _score(fixture: EvidenceFixture, rows: list[dict[str, Any]]) -> dict[str, Any]:
    scores = {"all": score_evidence(fixture, rows)}
    for split in ("calibration", "holdout"):
        subset = select_evidence_cases(fixture, split)
        ids = {case.id for case in subset.cases}
        scores[split] = score_evidence(
            subset, [row for row in rows if row["case_id"] in ids]
        )
    return scores


def _score_role(
    root: Path, fixture: EvidenceFixture, capture: dict[str, Any]
) -> dict[str, Any]:
    sources = _attest_sources(root, fixture, capture)
    expansions = capture["citation_expansions"]
    queries = {case.id: case.query for case in fixture.cases}
    surfaces = {}
    for surface in ("cli", "mcp"):
        rows = []
        for row in capture["common"]:
            case_id = row["case_id"]
            response = row[surface]
            _require(
                response.get("query") == queries.get(case_id)
                and case_id in queries
                and response.get("min_relevance") == fixture.abstention_floor,
                f"{surface} query or floor drift for {case_id}",
            )
            rows.append(observation(case_id, response, sources, expansions))
        surfaces[surface] = {"scores": _score(fixture, rows), "observations": rows}

    probes = {
        label: observation(label, response, sources, expansions)
        for label, response in capture["locator_probes"].items()
    }
    for kind in ("line_span", "headings", "document"):
        _require(
            any(
                hit["verified"] and hit["locator"]["kind"] == kind
                for hit in probes[kind]["passages"]
            ),
            f"no proven passage for {kind}",
        )
    ambiguous = [
        hit
        for hit in probes["ambiguity"]["passages"]
        if hit["document_id"] == "duplicate-passages.md"
        and "sable calibration seal" in hit["delivered_text"]
    ]
    _require(
        len(ambiguous) >= 2
        and all(hit.get("reason") == "ambiguous-text" for hit in ambiguous),
        "repeated baseline passages were not captured as ambiguous",
    )

    experiments = capture["candidate_experiments"]
    scored_experiments = {}
    for label, experiment in experiments.get("arms", {}).items():
        rows = [
            observation(row["case_id"], row["result"], sources, expansions)
            for row in experiment
        ]
        scored_experiments[label] = {
            "scores": _score(fixture, rows),
            "observations": rows,
            "metrics": [
                {"case_id": row["case_id"], **row["metrics"]} for row in experiment
            ],
        }
    degraded = experiments.get("degraded")
    if degraded is not None:
        _require(
            _outcome(degraded) == "degraded", "missing-source probe did not degrade"
        )
    return {
        "common": surfaces,
        "locator_probes": probes,
        "experiments": scored_experiments,
        "degraded_probe": observation("missing-source", degraded, sources, expansions)
        if degraded
        else None,
    }


def compare_captures(
    root: Path, baseline_file: Path, candidate_file: Path, out: Path
) -> None:
    """Score paired installed captures with identical frozen input identity."""
    fixture = load_evidence_fixture(
        root / "corpus", root / "corpus.json", root / "cases.json"
    )
    baseline, candidate = _read(baseline_file), _read(candidate_file)
    identity = {
        "id": fixture.corpus_id,
        "tree_sha256": fixture.tree_sha256,
        "manifest_sha256": fixture.manifest_sha256,
        "cases_sha256": fixture.cases_sha256,
    }
    for role, capture in (("baseline", baseline), ("candidate", candidate)):
        _require(
            capture["schema"] == CAPTURE_SCHEMA
            and capture["mode"] == "workflow"
            and capture["role"] == role
            and capture["fixture"] == identity
            and capture["settings"]["k"] == fixture.k
            and capture["settings"]["abstention_floor"] == fixture.abstention_floor,
            f"invalid or unmatched {role} evidence capture",
        )
    _require(
        baseline["settings"] == candidate["settings"],
        "effective search settings differ",
    )
    for field in ("revision", "python_version", "platform", "embedding_model"):
        _require(
            baseline["provenance"][field] == candidate["provenance"][field],
            f"capture {field} differs",
        )
    baseline_report = _score_role(root, fixture, baseline)
    candidate_report = _score_role(root, fixture, candidate)
    report = {
        "schema": REPORT_SCHEMA,
        "fixture": identity,
        "settings": baseline["settings"],
        "captures": {
            "baseline": _digest(baseline_file),
            "candidate": _digest(candidate_file),
        },
        "baseline_unsupported_options": baseline["candidate_experiments"]["options"],
        "baseline": baseline_report,
        "candidate": candidate_report,
        "summary": {
            surface: {
                role: result["common"][surface]["scores"]["all"]["summary"]
                for role, result in (
                    ("baseline", baseline_report),
                    ("candidate", candidate_report),
                )
            }
            for surface in ("cli", "mcp")
        },
    }
    out.mkdir(parents=True, exist_ok=False)
    path = out / "comparison.json"
    path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps({"comparison": str(path), "summary": report["summary"]}))
