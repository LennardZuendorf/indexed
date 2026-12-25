"""The connector suite's own machinery: the mocked wire, judgments and scoring.

No embedding model: every reader runs for real against ``MockApis`` here, and
the ranking itself is gated in ``tests/eval/test_connector_ranking.py``.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlencode

import pytest

from indexed.connectors.registry import CONNECTOR_REGISTRY
from indexed.eval import connector_suite as suite
from indexed.eval.connector_wire import (
    HOSTS,
    MockApis,
    UnmockedRequestError,
    WireRequest,
    parse_records,
)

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


def test_the_github_sync_reads_the_whole_corpus(apis: MockApis) -> None:
    """``engine.create`` takes this path, not ``read_all_documents``."""
    with apis.installed():
        connector = suite.build_connector("github", CORPUS)
        sync = connector.sync
        listing = sync.listing(frozenset())
        fetched = list(sync.fetch(sorted(listing.items)))

    expected = {record.id.replace("!", "#") for record in apis.records["github"]}
    assert set(listing.items) == {item.doc_id for item in fetched} == expected
    assert all(item.complete for item in fetched)


@pytest.mark.parametrize("source", ["confluence", "confluenceCloud"])
def test_partial_sync_lists_and_fetches_the_whole_corpus(
    source: str, apis: MockApis
) -> None:
    with apis.installed():
        connector = suite.build_connector(source, CORPUS)
        listing = connector.sync.listing(frozenset())
        fetched = list(connector.sync.fetch(sorted(listing.items)))
        documents = [d for f in fetched for d in connector.converter.convert(f.raw)]

    records = {record.id: record for record in apis.records[source]}
    assert set(listing.items) == {d["id"] for d in documents} == set(records)
    assert all(f.complete for f in fetched)
    for document in documents:
        text = " ".join(str(chunk["indexedData"]) for chunk in document["chunks"])
        for _, comment in records[document["id"]].comments:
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


def test_a_search_by_id_within_a_query_keeps_every_id(apis: MockApis) -> None:
    ids = [r.id for r in apis.records["confluence"][:2]]
    cql = f"id in ({','.join(ids)}) and (type=page)"
    url = f"https://{HOSTS['confluence']}/rest/api/content/search?{urlencode({'cql': cql})}"

    payload = apis.respond(WireRequest("GET", url, authorized=True, body={}))

    assert [page["id"] for page in payload["results"]] == ids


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


@pytest.mark.parametrize("source", ["jira", "jiraCloud"])
def test_partial_sync_runs_over_the_mocked_wire(source: str) -> None:
    """Listing, fetch and confirmation of the real reader, comments included."""
    from indexed.core.v2.sync import SyncState, read_changes

    apis = MockApis(CORPUS)
    records = apis.records[source]
    long = records[0]
    records[0] = replace(long, comments=tuple(("kim", f"reply{n}") for n in range(12)))

    def sync(state: SyncState):
        connector = suite.build_connector(source, CORPUS)
        return read_changes(
            source,
            connector.sync,
            connector.converter,
            state,
            {key: "" for key in state.tokens},
        )

    with apis.installed():
        first = sync(SyncState())
        deleted, edited, left = records[1:4]
        records[1:4] = [
            replace(edited, updated="2030-01-01T00:00:00.000+0000"),
            replace(left, attributes={**left.attributes, "outside_query": "yes"}),
        ]
        second = sync(first.state)

    assert len(first.documents) == len(first.state.tokens) == len(records) + 1
    text = next(d["text"] for d in first.documents if d["id"] == long.id)
    assert "reply11" in text
    # On Server, leaving the query is confirmed only after MIN_ABSENCE.
    now = [deleted.id] + ([left.id] if source == "jiraCloud" else [])
    assert second.deletions == sorted(now)
    assert [d["id"] for d in second.documents] == [edited.id]
