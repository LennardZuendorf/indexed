"""The connector suite's own machinery: the mocked wire, judgments and scoring.

No embedding model: every reader runs for real against ``MockApis`` here, and
the ranking itself is gated in ``tests/eval/test_connector_ranking.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from indexed.connectors.registry import CONNECTOR_REGISTRY
from indexed.eval import connector_suite as suite
from indexed.eval.connector_wire import MockApis, UnmockedRequestError, parse_records

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4] / "eval" / "connectors"
CORPUS = ROOT / "corpus"
REMOTE = [source for source in suite.SOURCES if source != "localFiles"]


@pytest.fixture(scope="module")
def apis() -> MockApis:
    return MockApis(CORPUS)


@pytest.fixture(scope="module")
def cases(apis: MockApis) -> suite.ConnectorCases:
    return suite.load_cases(ROOT / "cases.json", known=suite.corpus_keys(CORPUS, apis))


def test_every_registered_connector_is_judged(cases: suite.ConnectorCases) -> None:
    """A new connector without eval cases fails here, by name."""
    assert set(suite.SOURCES) == set(CONNECTOR_REGISTRY)
    assert {case.source for case in cases.cases} == set(CONNECTOR_REGISTRY)


@pytest.mark.parametrize("source", REMOTE)
def test_the_real_reader_sees_the_whole_corpus(source: str, apis: MockApis) -> None:
    """Every record, body and comment survives request, pages, parsing, chunking."""
    with apis.installed():
        connector = suite.build_connector(source, CORPUS)
        converted = [
            document
            for raw in connector.reader.read_all_documents()
            for document in connector.converter.convert(raw)
        ]

    records = {record.id.replace("!", "#"): record for record in apis.records[source]}
    assert {str(document["id"]) for document in converted} == set(records)
    assert len(converted) == len(records), "a page was read twice"
    for document in converted:
        record = records[str(document["id"])]
        text = " ".join(str(chunk["indexedData"]) for chunk in document["chunks"])
        assert record.title in text
        for _, comment in record.comments:
            assert comment.split()[0].strip("`") in text


def test_an_unmocked_request_never_reaches_the_network(apis: MockApis) -> None:
    import requests

    with apis.installed(), pytest.raises(UnmockedRequestError):
        requests.get("https://example.com/", timeout=1)


def test_an_unmocked_sync_httpx_request_is_refused(apis: MockApis) -> None:
    import httpx

    with apis.installed(), pytest.raises(UnmockedRequestError):
        httpx.get("https://example.com/", timeout=1)


def test_an_unauthenticated_request_is_refused(apis: MockApis) -> None:
    import requests

    with apis.installed(), pytest.raises(UnmockedRequestError):
        requests.get("https://jira.harbor.example/rest/api/2/search", timeout=1)


def test_records_parse_attributes_body_and_comments() -> None:
    (record,) = parse_records(
        "=== A-1 | Title\n@updated 2026-01-01\n@labels x\n\nBody.\n--- comment kim\nHi.\n"
    )

    assert (record.id, record.title, record.updated) == ("A-1", "Title", "2026-01-01")
    assert record.body.strip() == "Body."
    assert record.comments == (("kim", "Hi."),)


@pytest.mark.parametrize(
    "change, message",
    [
        ({"schema": "other"}, "schema"),
        ({"duplicate": True}, "duplicate"),
        ({"relevant": ["jira:NOPE-1"]}, "not in the corpus"),
        ({"split": "train"}, "unknown source or split"),
        ({"only": "jira"}, "needs answerable and unanswerable"),
    ],
)
def test_judgments_that_cannot_support_a_measurement_are_refused(
    tmp_path: Path, apis: MockApis, change: dict, message: str
) -> None:
    raw = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
    raw["schema"] = change.get("schema", raw["schema"])
    if "duplicate" in change:
        raw["cases"].append(raw["cases"][0])
    if "only" in change:
        raw["cases"] = [c for c in raw["cases"] if c["source"] == change["only"]]
    raw["cases"][0].update(
        {key: change[key] for key in ("relevant", "split") if key in change}
    )
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(suite.ConnectorSuiteError, match=message):
        suite.load_cases(path, known=suite.corpus_keys(CORPUS, apis))


def _observe(relevant: tuple, ranked: list) -> dict:
    case = suite.ConnectorCase("c", "jira", "keyword", "dev", "q", relevant)
    return suite.observe(case, ranked, view="scope", k=2, floor=0.45, elapsed_ms=1.0)


def test_an_answer_below_the_floor_is_found_but_not_answered() -> None:
    row = _observe(("jira:A",), [("jira:B", 0.6), ("jira:A", 0.4)])

    assert (row["rank"], row["answered"], row["leaked"]) == (2, False, False)


def test_summary_counts_ranks_answers_and_leaks() -> None:
    rows = [
        _observe(("jira:A",), [("jira:A", 0.9)]),
        _observe(("jira:A",), [("jira:B", 0.9), ("jira:A", 0.5)]),
        _observe((), [("jira:B", 0.5)]),
        _observe((), [("jira:B", 0.3)]),
    ]

    summary = suite.summarise(rows, k=2)

    assert (summary["hit@1"], summary["hit@2"], summary["mrr"]) == (0.5, 1.0, 0.75)
    assert (summary["answered"], summary["leaked"]) == (1.0, 1)
