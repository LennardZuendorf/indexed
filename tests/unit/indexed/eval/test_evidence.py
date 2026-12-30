"""Offline fixture and delivered-evidence contracts."""

import hashlib
import importlib.util
import json

import pytest


def digest(data):
    return hashlib.sha256(data).hexdigest()


def document(collection, document_id):
    return {"collection": collection, "document_id": document_id}


CODE = document("repo", "scope.py")
SPEC = document("spec", "scope.md")
ISSUE = document("issues", "org/repo#1")
TEXT = {
    "scope.py": b"lease\nrefresh\npublish\n",
    "scope.md": b"lease\nrefresh\npublish\n",
    "issue.md": "note\nconfigure café\n".encode(),
}


def span(doc, first, last):
    filename = "issue.md" if doc == ISSUE else doc["document_id"]
    return dict(
        doc,
        source_content_sha256=digest(TEXT[filename]),
        start_line=first,
        end_line=last,
    )


def write_json(path, payload):
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


def tree(files):
    return digest(
        "".join(
            f"{row['sha256']}  {row['path']}\n"
            for row in sorted(files, key=lambda row: row["path"])
        ).encode()
    )


@pytest.fixture
def fixture_files(tmp_path):
    root, manifest, cases = (
        tmp_path / "corpus",
        tmp_path / "corpus.json",
        tmp_path / "cases.json",
    )
    root.mkdir()
    files = []
    for doc, name in [(CODE, "scope.py"), (SPEC, "scope.md"), (ISSUE, "issue.md")]:
        data = TEXT[name]
        (root / name).write_bytes(data)
        files.append(dict(doc, path=name, sha256=digest(data), bytes=len(data)))
    identity = {"corpus_id": "test-evidence-1", "tree_sha256": tree(files)}
    write_json(
        manifest, dict(identity, schema="indexed.eval.evidence-corpus.v1", files=files)
    )
    write_json(
        cases,
        dict(
            identity,
            schema="indexed.eval.evidence-cases.v1",
            k=3,
            abstention_floor=0.45,
            cases=[
                {
                    "id": case,
                    "query": "Find the checkout rule",
                    "family": "scope",
                    "split": "holdout",
                    "expected_outcome": outcome,
                    "distractors": [SPEC],
                    "required_documents": [CODE, ISSUE] if case == "scope" else [],
                    "claims": [
                        {
                            "id": "rule",
                            "bundles": [
                                [span(CODE, 1, 2), span(ISSUE, 2, 2)],
                                [span(CODE, 3, 3)],
                            ],
                        },
                        {"id": "setup", "bundles": [[span(ISSUE, 2, 2)]]},
                    ]
                    if case == "scope"
                    else [],
                }
                for case, outcome in [
                    ("scope", "answer"),
                    ("absent", "abstained"),
                    ("empty", "healthy_empty"),
                    ("degraded", "unavailable"),
                ]
            ],
        ),
    )
    return root, manifest, cases


@pytest.fixture
def evidence():
    return importlib.import_module("indexed.eval.evidence")


def row(case_id, outcome, ranked=(), passages=()):
    return dict(
        case_id=case_id,
        outcome=outcome,
        ranked_documents=list(ranked),
        passages=list(passages),
    )


def delivered(doc, first, last, text, **overrides):
    passage = dict(span(doc, first, last), text=text, verified=True)
    return dict(passage, **overrides)


def observations(*passages):
    return [
        row("scope", "results", [CODE, ISSUE, SPEC], passages),
        row("absent", "abstained"),
        row("empty", "healthy_empty"),
        row("degraded", "unavailable"),
    ]


def test_scorer_module_is_available():
    assert importlib.util.find_spec("indexed.eval.evidence") is not None


@pytest.mark.parametrize("alternate", [False, True])
def test_claims_accept_either_bundle_and_union_split_spans(
    evidence, fixture_files, alternate
):
    code = (
        [delivered(CODE, 3, 3, "publish\n")]
        if alternate
        else [
            delivered(CODE, 2, 2, "refresh\n"),
            delivered(CODE, 1, 1, "lease\n"),
            delivered(CODE, 1, 1, "lease\n"),
        ]
    )
    report = evidence.score_evidence(
        evidence.load_evidence_fixture(*fixture_files),
        observations(*code, delivered(ISSUE, 2, 2, "configure café\n")),
    )
    case = report["cases"][0]
    assert case["supported_claims"] == ["rule", "setup"]
    assert case["complete"] is True
    assert case["gold_documents_found"] == 2
    assert case["spans_required"] == case["spans_found"] == 2
    assert report["summary"]["claim_recall"] == 1
    assert report["summary"]["span_recall"] == 1
    assert report["summary"]["healthy_negative_cases"] == 2
    assert report["summary"]["unhealthy_cases"] == 1


def test_wrong_source_and_unverified_stale_bytes_do_not_count(evidence, fixture_files):
    rows = observations(
        delivered(SPEC, 1, 2, "lease\nrefresh\n"),
        delivered(CODE, 1, 1, "lease\n"),
        delivered(
            CODE, 2, 2, "refresh\n", verified=False, source_content_sha256="b" * 64
        ),
        delivered(ISSUE, 2, 2, "configure café\n"),
    )
    case = evidence.score_evidence(
        evidence.load_evidence_fixture(*fixture_files), rows
    )["cases"][0]
    assert case["supported_claims"] == ["setup"]
    assert case["gold_documents_found"] == 2
    assert case["complete"] is False
    assert case["unverified_passages"] == 1


@pytest.mark.parametrize(
    "passage",
    [
        delivered(ISSUE, 2, 2, "configure caf"),
        delivered(CODE, 1, 1, "lease\n", source_content_sha256="b" * 64),
        delivered(CODE, 1, 88, "lease\n"),
    ],
)
def test_verified_passage_must_match_exact_canonical_lines(
    evidence, fixture_files, passage
):
    with pytest.raises(evidence.EvidenceDataError, match="span|text"):
        evidence.score_evidence(
            evidence.load_evidence_fixture(*fixture_files), observations(passage)
        )


def test_unsuccessful_source_coverage_is_separate_from_referrals(
    evidence, fixture_files
):
    rows = observations()
    rows[0] = row("scope", "degraded", [CODE])
    rows[1] = row("absent", "results", [SPEC])
    rows[2] = row("empty", "abstained")
    report = evidence.score_evidence(
        evidence.load_evidence_fixture(*fixture_files), rows
    )
    first, absent, empty, degraded = report["cases"]
    assert first["complete"] is None
    assert first["outcome"] == "degraded"
    assert first["gold_documents_found"] == 1
    assert absent["unexpected_referral"] is True
    assert absent["distractor_exposed"] is True
    assert empty["outcome_matches"] is False
    assert degraded["outcome_matches"] is True
    assert report["summary"]["healthy_answerable_cases"] == 0
    assert report["summary"]["healthy_negative_cases"] == 2
    assert report["summary"]["unhealthy_cases"] == 2
    assert report["summary"]["claim_recall"] is None
    assert report["summary"]["span_recall"] is None


@pytest.mark.parametrize("extra", [True, False])
def test_duplicate_or_missing_observations_are_invalid(evidence, fixture_files, extra):
    rows = observations()
    rows = [*rows, rows[0]] if extra else rows[:-1]
    with pytest.raises(evidence.EvidenceDataError, match="duplicate|missing"):
        evidence.score_evidence(evidence.load_evidence_fixture(*fixture_files), rows)


@pytest.mark.parametrize(
    "fault", ["drift", "hash", "duplicate", "escape", "symlink", "extra"]
)
def test_corpus_inventory_fails_closed(evidence, fixture_files, fault):
    root, manifest, _ = fixture_files
    payload = json.loads(manifest.read_bytes())
    if fault == "drift":
        (root / "scope.py").write_bytes(b"edited\n")
    elif fault == "hash":
        del payload["files"][0]["sha256"]
    elif fault == "duplicate":
        payload["files"][1].update(CODE)
    elif fault == "escape":
        payload["files"][0]["path"] = "../scope.py"
    elif fault == "symlink":
        (root / "scope.py").rename(root.parent / "scope.py")
        (root / "scope.py").symlink_to(root.parent / "scope.py")
    elif fault == "extra":
        (root / "extra").write_bytes(b"extra\n")
    write_json(manifest, payload)
    with pytest.raises(evidence.EvidenceDataError):
        evidence.load_evidence_fixture(*fixture_files)


@pytest.mark.parametrize("bad", [b"bad\r\n", b"bad", b"\xff\n", b"\xef\xbb\xbftext\n"])
def test_valid_hash_is_insufficient_for_noncanonical_text(evidence, fixture_files, bad):
    root, manifest, cases = fixture_files
    payload = json.loads(manifest.read_bytes())
    case_payload = json.loads(cases.read_bytes())
    (root / "scope.py").write_bytes(bad)
    payload["files"][0].update(sha256=digest(bad), bytes=len(bad))
    payload["tree_sha256"] = case_payload["tree_sha256"] = tree(payload["files"])
    write_json(manifest, payload)
    write_json(cases, case_payload)
    with pytest.raises(evidence.EvidenceDataError, match="UTF-8|LF"):
        evidence.load_evidence_fixture(*fixture_files)


def test_span_recall_deduplicates_bundled_anchors_and_scores_a_half_complete_claim(
    evidence, fixture_files
):
    _, _, cases = fixture_files
    payload = json.loads(cases.read_bytes())
    claims = payload["cases"][0]["claims"]
    claims.pop()
    bundle = claims[0]["bundles"][0]
    bundle.append(bundle[-1])
    write_json(cases, payload)

    report = evidence.score_evidence(
        evidence.load_evidence_fixture(*fixture_files),
        observations(
            delivered(CODE, 1, 1, "lease\n"), delivered(ISSUE, 2, 2, "configure café\n")
        ),
    )
    assert report["cases"][0]["spans_required"] == 2
    assert report["cases"][0]["spans_found"] == 1
    assert report["summary"]["span_recall"] == 0.5
    assert report["summary"]["claim_recall"] == 0


def test_span_recall_is_monotone_when_a_longer_alternative_overtakes(
    evidence, fixture_files
):
    _, _, cases = fixture_files
    payload = json.loads(cases.read_bytes())
    payload["cases"][0]["required_documents"].append(SPEC)
    payload["cases"][0]["distractors"] = []
    payload["cases"][0]["claims"] = [
        {
            "id": "rule",
            "bundles": [
                [span(CODE, 1, 1), span(CODE, 2, 2)],
                [
                    span(CODE, 1, 1),
                    span(CODE, 2, 2),
                    span(CODE, 3, 3),
                    span(SPEC, 1, 1),
                    span(SPEC, 2, 2),
                    span(SPEC, 3, 3),
                    span(ISSUE, 2, 2),
                ],
            ],
        },
        {"id": "setup", "bundles": [[span(ISSUE, 1, 1)]]},
    ]
    write_json(cases, payload)
    fixture = evidence.load_evidence_fixture(*fixture_files)
    original = [delivered(CODE, 1, 1, "lease\n"), delivered(ISSUE, 1, 1, "note\n")]
    before = evidence.score_evidence(fixture, observations(*original))
    after = evidence.score_evidence(
        fixture,
        observations(
            *original,
            delivered(CODE, 3, 3, "publish\n"),
            delivered(SPEC, 1, 1, "lease\n"),
            delivered(SPEC, 3, 3, "publish\n"),
        ),
    )
    assert (
        before["cases"][0]["spans_found"],
        before["cases"][0]["spans_required"],
    ) == (2, 3)
    assert (after["cases"][0]["spans_found"], after["cases"][0]["spans_required"]) == (
        5,
        8,
    )
    assert before["summary"]["claim_recall"] == after["summary"]["claim_recall"] == 0.5
    assert before["summary"]["span_recall"] == 0.75
    assert after["summary"]["span_recall"] == pytest.approx((4 / 7 + 1) / 2)


def test_select_split_preserves_fixture_identity_and_full_case_order(
    evidence, fixture_files
):
    _, _, cases = fixture_files
    payload = json.loads(cases.read_bytes())
    payload["cases"][1]["split"] = "calibration"
    write_json(cases, payload)
    fixture = evidence.load_evidence_fixture(*fixture_files)

    selected = evidence.select_evidence_cases(fixture, "holdout")
    assert [case.id for case in selected.cases] == ["scope", "empty", "degraded"]
    assert [case.id for case in fixture.cases] == [
        "scope",
        "absent",
        "empty",
        "degraded",
    ]
    assert selected.cases_sha256 == fixture.cases_sha256
    assert selected.manifest_sha256 == fixture.manifest_sha256
    assert selected.tree_sha256 == fixture.tree_sha256
    assert selected.documents is fixture.documents
    with pytest.raises(evidence.EvidenceDataError, match="missing|unexpected"):
        evidence.score_evidence(selected, observations())


def test_select_split_rejects_unknown_or_empty_split(evidence, fixture_files):
    fixture = evidence.load_evidence_fixture(*fixture_files)
    with pytest.raises(evidence.EvidenceDataError, match="split"):
        evidence.select_evidence_cases(fixture, "typo")
    with pytest.raises(evidence.EvidenceDataError, match="split"):
        evidence.select_evidence_cases(fixture, "calibration")


@pytest.mark.parametrize("distractor", [False, True])
def test_claim_span_must_reference_a_required_document(
    evidence, fixture_files, distractor
):
    _, _, cases = fixture_files
    payload = json.loads(cases.read_bytes())
    positive = payload["cases"][0]
    if not distractor:
        positive["distractors"] = []
    positive["claims"][0]["bundles"].append([span(SPEC, 1, 1)])
    write_json(cases, payload)
    with pytest.raises(evidence.EvidenceDataError, match="required document"):
        evidence.load_evidence_fixture(*fixture_files)
