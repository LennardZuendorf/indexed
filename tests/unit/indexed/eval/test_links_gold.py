"""The knowledge-graph gold set, questions, snapshot and flat-search scorer."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

from indexed.eval import links
from indexed.eval.connector_wire import MockApis

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
ROOT = REPO / "eval" / "links"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}")
SHA = re.compile(r"^[0-9a-f]{40}$")


@pytest.fixture(scope="module")
def snapshot() -> links.Snapshot:
    return links.load_snapshot(ROOT / "snapshot")


def _json(name: str) -> dict:
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def gold() -> list[dict]:
    return _json("gold.json")["trails"]


@pytest.fixture(scope="module")
def questions() -> list[dict]:
    return _json("questions.json")["questions"]


def _item(snapshot: links.Snapshot, number: int, kind: str) -> dict:
    item = snapshot.items[number]
    assert item["kind"] == kind, f"#{number} is a {item['kind']}"
    return item


def _text(item: dict) -> str:
    return f"{item['title']}\n{item['body']}"


def _check_quote(quote: str, stated_in: str | None, item: dict) -> None:
    """Only the Development panel can state a link without any PR text."""
    if stated_in != "development_panel":
        assert quote.strip(), f"#{item['number']}: empty quote"
    assert quote in _text(item), f"#{item['number']}: {quote!r}"


def test_empty_quote_needs_the_development_panel() -> None:
    item = {"number": 1, "title": "t", "body": "b"}
    _check_quote("", "development_panel", item)
    for stated_in in ("body", "title", None):
        with pytest.raises(AssertionError):
            _check_quote("", stated_in, item)


def test_gold_ids_exist_in_snapshot(snapshot, gold, questions) -> None:
    files = snapshot.meta["files"]
    assert len({t["id"] for t in gold}) == len(gold)
    for trail in gold:
        assert trail["path"] in files, trail["id"]
        assert 1 <= trail["line"] <= files[trail["path"]]["lines"], trail["id"]
        assert trail["labelled_by"], trail["id"]
        if trail["blame"] is not None:
            assert SHA.match(trail["blame"]["commit"]), trail["id"]
        pr = _item(snapshot, trail["pr"], "pull_request") if trail["pr"] else None
        for issue in trail["issues"]:
            _item(snapshot, issue["number"], "issue")
            assert pr is not None, trail["id"]
            _check_quote(issue["quote"], issue["stated_in"], pr)
            assert issue["relation"] in {"closes", "mentions"}
    stated = {(t["pr"], i["number"]): i["stated_in"] for t in gold for i in t["issues"]}
    for question in questions:
        pr = _item(snapshot, question["pr"], "pull_request")
        _item(snapshot, question["issue"], "issue")
        link = (question["pr"], question["issue"])
        _check_quote(question["evidence"], stated.get(link), pr)
        assert question["labelled_by"], question["id"]


def test_questions_carry_no_ids_or_paths(questions) -> None:
    for question in questions:
        text = question["question"]
        assert text.startswith("Why ") and text.endswith("?"), question["id"]
        assert not re.search(r"[0-9#/\\]|https?:|\w\.[a-z]{1,4}\b", text), question[
            "id"
        ]


def test_gold_minimum_counts(gold, questions) -> None:
    assert len(gold) >= 20
    assert sum(1 for t in gold if t["pr"]) >= 15
    assert sum(1 for t in gold if t["issues"]) >= 10
    cases = [t["case"] for t in gold if t["case"] != "linked"]
    assert len(cases) >= 5
    assert {"no_issue", "direct_commit", "stacked", "dirty"} <= set(cases)
    assert len(questions) == 40
    assert len({q["id"] for q in questions}) == 40
    assert len({q["question"] for q in questions}) == 40


def test_thresholds_record_the_approval() -> None:
    thresholds = _json("thresholds.json")
    assert thresholds["approved_on"] == "2026-12-24"
    assert set(thresholds["gates"]) == {"G1", "G2", "G3", "G4", "G5"}


def test_snapshot_is_text_without_email_addresses() -> None:
    for path in (ROOT / "snapshot").rglob("*"):
        if path.is_file():
            assert not EMAIL.search(path.read_text(encoding="utf-8")), path.name


def _capture_module():
    spec = importlib.util.spec_from_file_location(
        "capture_links_snapshot", REPO / "scripts" / "capture_links_snapshot.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_capture_redacts_addresses() -> None:
    redact = _capture_module().redact
    assert redact("mail a.b+c@ex-ample.co.uk now") == "mail <email> now"
    assert redact("actions/checkout@v4") == "actions/checkout@v4"


def _page(more: bool, cursor: str) -> dict:
    return {"hasNextPage": more, "endCursor": cursor if more else None}


def _connection(nodes: list, more: bool = False, cursor: str = "") -> dict:
    return {"nodes": nodes, "pageInfo": _page(more, cursor)}


def _fake_github(seen: list[tuple]):
    """Two outer pages; PR 1 has three pages of files, two of the other lists."""

    def post(query: str, variables: dict) -> dict:
        after = variables["after"]
        if "number" not in variables:
            seen.append(("pulls", after))
            node = {
                "number": 1 if after is None else 2,
                "body": "x@example.org",
                "closingIssuesReferences": _connection([], after is None, "r1"),
                "commits": _connection([], after is None, "m1"),
                "files": _connection([], after is None, "f1"),
            }
            pulls = _connection([node], after is None, "c1")
            return {"data": {"repository": {"pullRequests": pulls}}}
        name = next(
            n
            for n in ("closingIssuesReferences", "commits", "files")
            if f"{n}(" in query
        )
        seen.append((name, variables["number"], after))
        inner = _connection([], after == "f1", "f2")
        return {"data": {"repository": {"pullRequest": {name: inner}}}}

    return post


def test_capture_graphql_follows_outer_and_inner_cursors(tmp_path: Path) -> None:
    module = _capture_module()
    seen: list[tuple] = []

    assert module.capture_graphql("o/r", tmp_path, _fake_github(seen)) == 6

    assert seen == [
        ("pulls", None),
        ("closingIssuesReferences", 1, "r1"),
        ("commits", 1, "m1"),
        ("files", 1, "f1"),
        ("files", 1, "f2"),
        ("pulls", "c1"),
    ]
    assert sorted(p.name for p in (tmp_path / "graphql").iterdir()) == [
        "pr-1-closingIssuesReferences-001.json",
        "pr-1-commits-001.json",
        "pr-1-files-001.json",
        "pr-1-files-002.json",
        "pulls-001.json",
        "pulls-002.json",
    ]
    first = (tmp_path / "graphql" / "pulls-001.json").read_text(encoding="utf-8")
    assert "<email>" in first and "x@example.org" not in first


def test_capture_graphql_drops_stale_pages(tmp_path: Path) -> None:
    module = _capture_module()
    stale = tmp_path / "graphql" / "pulls-009.json"
    stale.parent.mkdir()
    stale.write_text("{}", encoding="utf-8")

    module.capture_graphql("o/r", tmp_path, _fake_github([]))

    assert not stale.exists()
    assert [p.name for p in tmp_path.iterdir()] == ["graphql"]


def test_capture_shows_why_gh_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _capture_module()

    def fail(args, **kwargs):
        raise subprocess.CalledProcessError(1, args, b"", b"HTTP 401: Bad credentials")

    monkeypatch.setattr(module.subprocess, "run", fail)

    with pytest.raises(RuntimeError, match="HTTP 401: Bad credentials"):
        module._gh("repos/o/r")


def test_wire_serves_snapshot_through_github_connector(snapshot) -> None:
    apis = MockApis(REPO / "eval" / "connectors" / "corpus")
    apis.records["github"] = links.github_records(snapshot)
    with apis.installed():
        documents = list(links.build_connector(snapshot).reader.read_all_documents())

    by_id = {d["id"]: d for d in documents}
    assert len(by_id) == len(snapshot.items)
    repo = snapshot.meta["repo"]
    merged = next(i for i in snapshot.items.values() if i["state"] == "merged")
    assert by_id[f"{repo}#{merged['number']}"]["state"] == "MERGED"


def test_score_flat_counts_hits_at_k() -> None:
    questions = [
        {"id": "a", "issue": 1},
        {"id": "b", "issue": 2},
        {"id": "c", "issue": 3},
    ]
    results = {"a": [1, 9], "b": [9, 8, 7, 6, 5, 2], "c": []}

    report = links.score_flat(questions, results, k=5)

    assert (report.hits, report.total, report.hit_rate) == (1, 3, round(1 / 3, 6))
    assert [case["rank"] for case in report.cases] == [1, 6, None]


def test_score_flat_refuses_a_missing_result() -> None:
    with pytest.raises(KeyError):
        links.score_flat([{"id": "a", "issue": 1}], {}, k=5)


def test_main_writes_the_baseline_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from indexed.core import engine
    from indexed.mcp import formatting

    asked: list[dict] = []

    def search(query: str, **options) -> dict:
        asked.append(options)
        return {}

    repo = links.load_snapshot(ROOT / "snapshot").meta["repo"]
    payload = {"documents": [{"id": f"{repo}#129"}]}
    monkeypatch.setattr(engine, "create", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, "search", search)
    monkeypatch.setattr(formatting, "build_search_payload", lambda *args: payload)
    out = tmp_path / "baseline.json"

    assert links.main(["--root", str(ROOT), "--out", str(out)]) == 0

    report = json.loads(out.read_text(encoding="utf-8"))
    assert (report["total"], report["k"]) == (40, 5)
    assert report["hits"] == sum(1 for c in report["cases"] if c["issue"] == 129)
    assert report["configuration"]["rerank"] is True
    assert {(o["ranking"], o["rerank"]) for o in asked} == {("hybrid", True)}


def test_baseline_was_measured_on_these_inputs(questions) -> None:
    report = _json("baseline.json")
    for name, path in (
        ("items_sha256", ROOT / "snapshot" / "items.jsonl"),
        ("questions_sha256", ROOT / "questions.json"),
    ):
        assert report["inputs"][name] == hashlib.sha256(path.read_bytes()).hexdigest()
    results = {case["id"]: case["top"] for case in report["cases"]}
    assert links.score_flat(questions, results).hits == report["hits"]
