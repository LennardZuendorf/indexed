"""Keep the frozen release evidence inputs runnable without a search model."""

from hashlib import sha256
import json
from pathlib import Path

from indexed.eval.evidence import load_evidence_fixture, select_evidence_cases

ROOT = Path(__file__).resolve().parents[2] / "eval" / "evidence"


def test_frozen_release_evidence_uses_the_three_sources_and_separate_splits() -> None:
    fixture = load_evidence_fixture(
        ROOT / "corpus", ROOT / "corpus.json", ROOT / "cases.json"
    )

    assert {collection for collection, _ in fixture.documents} == {
        "quarry-repo",
        "quarry-spec",
        "quarry-issues",
    }
    for split in ("calibration", "holdout"):
        subset = select_evidence_cases(fixture, split)
        assert subset.cases_sha256 == fixture.cases_sha256
        assert all(case.split == split for case in subset.cases)
        assert any(case.outcome == "answer" for case in subset.cases)
        assert any(case.outcome == "abstained" for case in subset.cases)
    scope = next(
        case for case in fixture.cases if case.id == "request-scope-investigation"
    )
    assert {collection for collection, _ in scope.documents} == {
        "quarry-spec",
        "quarry-issues",
    }


def test_recorded_issue_parts_resolve_to_the_pinned_canonical_text() -> None:
    recordings = ROOT / "recordings"
    provenance = json.loads((recordings / "provenance.json").read_bytes())
    raw = (recordings / provenance["recording"]).read_bytes()
    assert sha256(raw).hexdigest() == provenance["sha256"]

    for issue in json.loads(raw)["issues"]:
        name = f"issues/{issue['number']}.md"
        lines = (ROOT / "corpus" / name).read_text(encoding="utf-8").splitlines()
        body, *comments = provenance["parts"][name]
        assert body["url"] == issue["html_url"]
        assert (
            "\n".join(lines[body["start_line"] - 1 : body["end_line"]]) == issue["body"]
        )
        for comment, location in zip(issue["comments"], comments, strict=True):
            assert (location["id"], location["url"]) == (
                comment["id"],
                comment["html_url"],
            )
            assert "\n".join(
                lines[location["start_line"] - 1 : location["end_line"]]
            ) == (f"Comment by {comment['user']['login']}:\n\n{comment['body']}")
