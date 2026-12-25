"""Partial sync of Jira: listing, fetch and confirmation through the real readers.

``FakeJira`` answers at the transport, so requests, paging and parsing all run.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from requests.adapters import HTTPAdapter

from indexed.connectors.jira import JiraCloudConnector, JiraConnector
from indexed.connectors.jira._jql import where_clause
from indexed.core.errors import UnsafeDeletionError
from indexed.core.v2.sync import SyncState, read_changes
from indexed.protocols import MIN_ABSENCE
from indexed.utils.strict_reads import IncompleteReadError, strict_reads

pytestmark = pytest.mark.connectors

PAGE = 2
FLAVOURS = ["cloud", "server"]


class FakeJira:
    """``issues`` maps a key to ``{id, updated, comments}``."""

    def __init__(self, cloud: bool, *keys: str) -> None:
        self.cloud = cloud
        self.host = "acme.atlassian.net" if cloud else "jira.acme.example"
        self.issues: dict[str, dict[str, Any]] = {}
        for key in keys or ("OPS-1", "OPS-2", "OPS-3"):
            self.add(key)
        self.moved: dict[str, str] = {}  # old key -> new key
        self.outside_query: set[str] = set()
        self.anonymous = False
        self.seraph_failed_after: int | None = None
        self.errors: set[str] = set()  # ids bulkfetch reports instead of returning
        self.batch_errors: set[str] = set()  # the same, only in a batch of several
        self.unindexed: set[str] = set()  # readable by key, unknown to any search
        self.public: set[str] = set()  # all an anonymous caller is shown
        self.comment_updated: dict[tuple[str, int], str] = {}
        self.attachments: dict[str, list[str]] = {}
        self.location = ""  # sent with a 3xx answer
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.hook: Callable[[str, str, dict[str, Any]], Any] | None = None

    def add(self, key: str, updated: str = "t1", comments: int = 0) -> None:
        self.issues[key] = {
            "id": str(10_000 + len(self.issues)),
            "updated": updated,
            "comments": [f"note {key} number {n}" for n in range(comments)],
        }

    def connector(self) -> Any:
        url = f"https://{self.host}"
        query = 'project = OPS AND text ~ "order by" ORDER BY updated DESC'
        if self.cloud:
            return JiraCloudConnector(url, query, "a@b.example", "token")
        return JiraConnector(url, query, token="token")

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeJira:
        monkeypatch.setattr(
            HTTPAdapter, "send", lambda _, prepared, **__: self._send(prepared)
        )
        return self

    def queries(self) -> list[str]:
        return [b["jql"] for _, p, b in self.calls if "search" in p]

    # --- the server -----------------------------------------------------------

    def _send(self, prepared: Any) -> requests.Response:
        parts = urlsplit(prepared.url)
        body = json.loads(prepared.body) if prepared.body else {}
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        path = re.sub(r"^/rest/api/[23]/", "", parts.path)
        self.calls.append((prepared.method, path, {**params, **body}))
        response = requests.Response()
        response.url = prepared.url
        response.request = prepared
        status, payload = 200, None
        if self.hook:
            status, payload = self.hook(prepared.method, path, {**params, **body}) or (
                200,
                None,
            )
        if payload is None:
            status, payload = self._answer(path, {**params, **body})
        if (
            self.seraph_failed_after is not None
            and len(self.calls) > self.seraph_failed_after
        ):
            response.headers["X-Seraph-LoginReason"] = "AUTHENTICATED_FAILED"
        response.status_code = status
        if 300 <= status < 400:
            response.headers["Location"] = self.location
        response._content = (
            payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        )
        return response

    def _comment(self, key: str, n: int) -> dict[str, Any]:
        text = self.issues[key]["comments"][n]
        body: Any = text
        if self.cloud:
            node = {"type": "text", "text": text}
            body = {"content": [{"type": "paragraph", "content": [node]}]}
        updated = self.comment_updated.get((key, n), "c1")
        return {"id": str(n), "body": body, "updated": updated}

    def _issue(self, key: str) -> dict[str, Any]:
        issue = self.issues[key]
        comments = [self._comment(key, n) for n in range(len(issue["comments"]))]
        return {
            "id": issue["id"],
            "key": key,
            "self": f"https://{self.host}/rest/api/2/issue/{issue['id']}",
            "fields": {
                "summary": f"Summary of {key}",
                "updated": issue["updated"],
                "comment": {"comments": comments[:PAGE], "total": len(comments)},
                "attachment": [{"id": i} for i in self.attachments.get(key, [])],
            },
        }

    def _listed(self, key: str, fields: list[str]) -> dict[str, Any]:
        """A search hit, with the requested fields only."""
        issue = self._issue(key)
        issue["fields"] = {k: v for k, v in issue["fields"].items() if k in fields}
        return issue

    def _visible(self) -> list[str]:
        return [k for k in self.issues if not self.anonymous or k in self.public]

    def _matches(self, jql: str) -> list[str]:
        if match := re.search(r"\bkey in \(([^)]*)\)", jql):
            return [k for k in re.findall(r"[\w-]+", match[1]) if k in self.issues]
        found = [k for k in self._visible() if k not in self.unindexed]
        if not jql.startswith("id in"):  # the stored clause applies
            found = [k for k in found if k not in self.outside_query]
        if match := re.search(r"\bid in \(([^)]*)\)", jql):
            ids = set(re.findall(r"\d+", match[1]))
            return [k for k in found if self.issues[k]["id"] in ids]
        return found

    def _answer(self, path: str, data: dict[str, Any]) -> tuple[int, Any]:
        missing = 404, {"errorMessages": ["Issue Does Not Exist"]}
        if path == "myself":
            if self.anonymous:
                return 401, {"errorMessages": ["not signed in"]}
            return 200, {"accountId": "me", "name": "me"}
        if path == "search/jql":
            found = self._matches(data["jql"])
            start = int(data.get("nextPageToken") or 0)
            page: dict[str, Any] = {
                "issues": [
                    self._listed(k, data["fields"]) for k in found[start : start + PAGE]
                ]
            }
            if start + PAGE < len(found):
                page["nextPageToken"] = str(start + PAGE)
            return 200, page
        if path == "search":
            found = self._matches(data["jql"])
            if "key in" in data["jql"]:
                asked = re.findall(r'"([\w-]+)"', data["jql"])
                if any(k not in self.issues and k not in self.moved for k in asked):
                    return 400, {"errorMessages": ["An issue does not exist"]}
                found = [self.moved.get(k, k) for k in asked]
            start = int(data.get("startAt", 0))
            issues = [
                self._listed(k, data["fields"]) for k in found[start : start + PAGE]
            ]
            # A total far too low must not end the listing.
            return 200, {"issues": issues, "total": 1}
        if path == "issue/bulkfetch":
            keys = [self.moved.get(k, k) for k in data["issueIdsOrKeys"]]
            found_keys = [k for k in keys if k in self._visible()]
            broken = self.errors | (self.batch_errors if len(keys) > 1 else set())
            errors = [
                {"id": self.issues[k]["id"], "errorMessage": "try again"}
                for k in found_keys
                if self.issues[k]["id"] in broken
            ]
            issues = [
                self._issue(k) for k in found_keys if self.issues[k]["id"] not in broken
            ]
            return 200, {"issues": issues, "issueErrors": errors}
        if match := re.fullmatch(r"issue/([\w-]+)(/comment)?", path):
            key = self.moved.get(match[1], match[1])
            if key not in self.issues:
                return missing
            if not match[2]:
                return 200, self._issue(key)
            comments = self.issues[key]["comments"]
            start = int(data.get("startAt", 0))
            return 200, {
                "comments": [
                    self._comment(key, n)
                    for n in range(start, min(start + PAGE, len(comments)))
                ]
            }
        raise AssertionError(f"unexpected request: {path}")


@pytest.fixture(params=FLAVOURS)
def jira(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> FakeJira:
    return FakeJira(request.param == "cloud").install(monkeypatch)


def _indexed(jira: FakeJira) -> SyncState:
    """The state after a first sync."""
    return _sync(jira, SyncState()).state


def _sync(jira: FakeJira, state: SyncState, **kwargs: Any) -> Any:
    connector = jira.connector()
    return read_changes(
        "c",
        connector.sync,
        connector.converter,
        state,
        {key: "" for key in state.tokens},
        **kwargs,
    )


def _ids(result: Any) -> list[str]:
    return sorted(d["id"] for d in result.documents)


def _gone(jira: FakeJira, *keys: str) -> set[str]:
    return jira.connector().sync.confirm_gone(
        list(keys), absent_since=dict.fromkeys(keys, datetime.now(timezone.utc))
    )


def test_a_first_sync_reads_every_page(jira: FakeJira) -> None:
    result = _sync(jira, SyncState())

    assert _ids(result) == ["OPS-1", "OPS-2", "OPS-3"]
    assert set(result.state.tokens) == {"OPS-1", "OPS-2", "OPS-3"}
    assert all(t.startswith("t1:") for t in result.state.tokens.values())
    assert result.state.containers == dict.fromkeys(result.state.tokens, "OPS")
    # The stored query lists as it is, ORDER BY included.
    assert jira.queries()[0].endswith("ORDER BY updated DESC")


def test_unchanged_issues_are_not_fetched(jira: FakeJira) -> None:
    state = _indexed(jira)
    jira.calls.clear()

    result = _sync(jira, state)

    assert (result.documents, result.deletions) == ([], [])
    assert not [p for _, p, _ in jira.calls if "bulkfetch" in p or "comment" in p]


def _age(state: SyncState, *keys: str, by: timedelta = MIN_ABSENCE) -> SyncState:
    """``state`` as if ``keys`` had first been missed ``by`` ago."""
    since = datetime.now(timezone.utc) - by
    state.absent_since.update(dict.fromkeys(keys, since))
    return state


def test_edited_deleted_moved_and_left_the_query(jira: FakeJira) -> None:
    for key in ("OPS-4", "OPS-5"):
        jira.add(key)
    state = _indexed(jira)
    jira.issues["OPS-1"]["updated"] = "t2"
    del jira.issues["OPS-2"]
    jira.issues["WEB-9"] = jira.issues.pop("OPS-3")  # moved: same id, new key
    jira.moved["OPS-3"] = "WEB-9"
    jira.outside_query = {"OPS-4"}
    jira.calls.clear()

    result = _sync(jira, state)

    # Cloud's query check is consistent; Server's index may lag, so it waits.
    now = ["OPS-2", "OPS-3"] + (["OPS-4"] if jira.cloud else [])
    assert result.deletions == now
    assert _ids(result) == ["OPS-1", "WEB-9"]
    assert result.state.containers["WEB-9"] == "WEB"
    scoped = [q for q in jira.queries() if ") AND id in (" in q]
    assert scoped[-1].startswith('(project = OPS AND text ~ "order by") AND id in (')
    if jira.cloud:
        searches = [b for _, p, b in jira.calls if p == "search/jql"]
        assert searches[-1]["reconcileIssues"] == [int(jira.issues["OPS-4"]["id"])]
    else:
        assert "OPS-4" in result.state.absent_since
        later = _sync(jira, _age(result.state, "OPS-4"))
        assert later.deletions == ["OPS-4"]


def test_an_issue_the_listing_missed_is_kept(jira: FakeJira) -> None:
    assert _gone(jira, "OPS-1") == set()


def test_a_stale_server_index_deletes_nothing(monkeypatch) -> None:
    jira = FakeJira(False).install(monkeypatch)
    state = _indexed(jira)
    jira.unindexed = {"OPS-2"}

    first = _sync(jira, state)
    later = _sync(jira, _age(first.state, "OPS-2", by=timedelta(days=3)))

    assert first.deletions == later.deletions == []


def test_public_results_after_a_revoked_token_delete_nothing(jira: FakeJira) -> None:
    """200 with public issues only and no header: only ``/myself`` can tell."""
    state = _indexed(jira)
    jira.public = {"OPS-1"}

    def revoke(method: str, path: str, data: dict[str, Any]) -> None:
        if path.startswith("search"):
            jira.anonymous = True

    jira.hook = revoke

    with pytest.raises(requests.HTTPError, match="401"):
        _sync(jira, _age(state, "OPS-2", "OPS-3"))


def test_edit_and_delete_between_listing_pages(jira: FakeJira) -> None:
    state = _indexed(jira)

    def change(method: str, path: str, data: dict[str, Any]) -> None:
        if data.get("startAt") or data.get("nextPageToken"):
            jira.hook = None
            jira.issues["OPS-2"]["updated"] = "t2"
            del jira.issues["OPS-1"]  # shifts OPS-3 past the next offset

    jira.hook = change

    first = _sync(jira, state)
    second = _sync(jira, first.state)

    assert first.deletions == []
    assert second.deletions == ["OPS-1"]
    assert _ids(second) == ["OPS-2"]


def test_more_than_fifty_confirmations(jira: FakeJira) -> None:
    keys = [f"OPS-{n}" for n in range(100, 230)]
    for key in keys:
        jira.add(key)
    state = _indexed(jira)
    jira.outside_query = set(keys[:60])
    jira.calls.clear()

    result = _sync(jira, _age(state, *keys[:60]))

    assert result.deletions == sorted(keys[:60])
    checks = [b for _, p, b in jira.calls if "id in (" in str(b.get("jql"))]
    sizes = {len(re.findall(r"\d+", b["jql"].rpartition("id in ")[2])) for b in checks}
    assert max(sizes) == 50
    assert all(len(b.get("reconcileIssues", [])) <= 50 for b in checks)


def _warn(jira: FakeJira, message: str, when: str) -> None:
    def hook(method: str, path: str, data: dict[str, Any]) -> Any:
        if path == "search/jql" and when in data["jql"]:
            return 200, {"issues": [], "warnings": [{"message": message}]}

    jira.hook = hook


def test_a_truncated_cloud_listing_fails(monkeypatch) -> None:
    jira = FakeJira(True).install(monkeypatch)
    _warn(jira, "Results were truncated due to an ingestion limit", "project")

    with pytest.raises(IncompleteReadError, match="truncated"):
        _sync(jira, SyncState())


def test_a_warning_makes_a_confirmation_inconclusive(monkeypatch) -> None:
    jira = FakeJira(True).install(monkeypatch)
    jira.outside_query = {"OPS-2"}
    _warn(jira, "Something odd", "id in")

    assert _gone(jira, "OPS-2") == set()


@pytest.mark.parametrize("change", ["edited", "deleted", "added", "attachment"])
def test_a_child_change_without_a_moved_updated(jira: FakeJira, change: str) -> None:
    jira.add("OPS-4", comments=2)
    jira.attachments["OPS-4"] = ["1"]

    def sync(state: SyncState) -> Any:
        connector = jira.connector()
        connector._reader.include_attachments = True
        connector._reader.fields = "summary,comment,attachment,updated"
        connector._reader.download_attachments = lambda issue: True
        return read_changes(
            "c",
            connector.sync,
            connector.converter,
            state,
            dict.fromkeys(state.tokens, ""),
        )

    state = sync(SyncState()).state
    assert sync(state).documents == []
    comments = jira.issues["OPS-4"]["comments"]
    if change == "edited":
        jira.comment_updated["OPS-4", 0] = "c2"
    elif change == "deleted":
        comments.pop()
    elif change == "added":
        comments.append("new")
    else:
        jira.attachments["OPS-4"] = ["2"]

    assert _ids(sync(state)) == ["OPS-4"]


@pytest.mark.parametrize("kept", [0, PAGE])
def test_a_comment_listing_that_ends_early_is_incomplete(
    jira: FakeJira, kept: int
) -> None:
    jira.add("OPS-4", comments=5)

    def short(method: str, path: str, data: dict[str, Any]) -> Any:
        if path.endswith("comment"):
            start = int(data.get("startAt", 0))
            page = [jira._comment("OPS-4", n) for n in range(start, kept)]
            return 200, {"comments": page[:PAGE]}

    jira.hook = short

    result = _sync(jira, SyncState())

    assert "OPS-4" not in result.state.tokens
    text = next(d["text"] for d in result.documents if d["id"] == "OPS-4")
    assert "number 1" in text  # the embedded batch is not lost


def test_a_redirect_is_refused_and_names_the_target(jira: FakeJira) -> None:
    jira.location = "https://sso.acme.example/login?ticket=secret"
    jira.hook = lambda m, p, d: (302, {}) if p == "myself" else None

    with pytest.raises(requests.HTTPError, match="sso.acme.example/login") as caught:
        _sync(jira, SyncState())

    assert "secret" not in str(caught.value)
    assert len(jira.calls) == 1


def test_cloud_keys_a_batch_could_not_resolve_are_asked_singly(monkeypatch) -> None:
    jira = FakeJira(True).install(monkeypatch)
    jira.batch_errors = {jira.issues["OPS-2"]["id"]}
    sync = jira.connector().sync

    assert _gone(jira, "OPS-2", "OPS-9") == {"OPS-9"}
    with strict_reads():
        fetched = list(sync.fetch(["OPS-1", "OPS-2"]))
    assert [(f.doc_id, f.complete) for f in fetched] == [
        ("OPS-1", True),
        ("OPS-2", True),
    ]


@pytest.mark.parametrize("failure", [502, 504, "timeout"])
def test_server_splits_a_batch_on_gateway_errors_and_timeouts(
    monkeypatch, failure: int | str
) -> None:
    jira = FakeJira(False).install(monkeypatch)
    monkeypatch.setattr("indexed.utils.retry.time.sleep", lambda _: None)

    def too_big(method: str, path: str, data: dict[str, Any]) -> Any:
        if data.get("jql", "").count('"OPS-') > 1:
            if failure == "timeout":
                raise requests.ReadTimeout("slow")
            return failure, {}

    jira.hook = too_big

    with strict_reads():
        fetched = list(jira.connector().sync.fetch(["OPS-1", "OPS-2", "OPS-3"]))

    assert [f.doc_id for f in fetched] == ["OPS-1", "OPS-2", "OPS-3"]


@pytest.mark.parametrize("how", ["listing", "confirmation"])
def test_an_anonymous_answer_deletes_nothing(jira: FakeJira, how: str) -> None:
    state = _indexed(jira)
    del jira.issues["OPS-2"]
    jira.anonymous = how == "listing"
    if how == "confirmation":

        def revoke(method: str, path: str, data: dict[str, Any]) -> None:
            if path == "issue/bulkfetch" or path == "issue/OPS-2":
                jira.anonymous = True

        jira.hook = revoke

    with pytest.raises(requests.HTTPError, match="401"):
        _sync(jira, state)


def test_a_rejected_token_answered_with_200_is_a_failure(jira: FakeJira) -> None:
    jira.seraph_failed_after = 1

    with pytest.raises(RuntimeError, match="rejected the credentials"):
        _sync(jira, SyncState())


def test_an_identity_answer_without_a_user_is_a_failure(jira: FakeJira) -> None:
    jira.hook = lambda m, p, d: (200, {"self": "x"}) if p == "myself" else None

    with pytest.raises(RuntimeError, match="who is signed in"):
        _sync(jira, SyncState())


def test_comments_past_the_first_batch_are_read(jira: FakeJira) -> None:
    jira.add("OPS-4", comments=5)

    result = _sync(jira, SyncState())

    document = next(d for d in result.documents if d["id"] == "OPS-4")
    assert all(f"OPS-4 number {n}" in document["text"] for n in range(5))
    assert result.state.tokens["OPS-4"].startswith("t1:")


@pytest.mark.parametrize("strict", [True, False])
def test_a_failed_comment_page(jira: FakeJira, strict: bool) -> None:
    jira.add("OPS-4", comments=5)
    jira.hook = lambda m, p, d: (
        (403, {"errorMessages": ["no"]}) if p.endswith("comment") else None
    )

    if strict:
        with pytest.raises(IncompleteReadError, match="OPS-4"), strict_reads():
            _sync(jira, SyncState())
    else:
        result = _sync(jira, SyncState())
        assert "OPS-4" in _ids(result)
        assert "OPS-4" not in result.state.tokens


@pytest.mark.parametrize("path", ["bulkfetch", "comment"])
def test_an_item_deleted_between_listing_and_fetch_is_skipped(
    jira: FakeJira, path: str
) -> None:
    jira.add("OPS-4", comments=5)

    def delete(method: str, request: str, data: dict[str, Any]) -> None:
        fetching = path == "bulkfetch" and (
            request == "issue/bulkfetch" or "key in" in data.get("jql", "")
        )
        if fetching or (path == "comment" and request.endswith("comment")):
            jira.issues.pop("OPS-4", None)

    jira.hook = delete

    with strict_reads():
        result = _sync(jira, SyncState())

    assert _ids(result) == ["OPS-1", "OPS-2", "OPS-3"]


def test_server_splits_a_batch_and_drops_a_moved_issue(monkeypatch) -> None:
    jira = FakeJira(False).install(monkeypatch)
    sync = jira.connector().sync
    jira.issues["WEB-1"] = jira.issues.pop("OPS-2")
    jira.moved["OPS-2"] = "WEB-1"

    fetched = list(sync.fetch(["OPS-1", "OPS-2", "OPS-3", "OPS-9"]))

    assert [f.doc_id for f in fetched] == ["OPS-1", "OPS-3"]


@pytest.mark.parametrize("strict", [True, False])
def test_server_issue_that_cannot_be_read(monkeypatch, strict: bool) -> None:
    jira = FakeJira(False).install(monkeypatch)
    monkeypatch.setattr("indexed.utils.retry.time.sleep", lambda _: None)

    def broken(method: str, path: str, data: dict[str, Any]) -> Any:
        if '"OPS-2"' in data.get("jql", "") or path == "issue/OPS-2":
            return 500, {"errorMessages": ["boom"]}

    jira.hook = broken
    sync = jira.connector().sync

    if strict:
        with pytest.raises(IncompleteReadError, match="OPS-2"), strict_reads():
            list(sync.fetch(["OPS-1", "OPS-2"]))
    else:
        assert [f.doc_id for f in sync.fetch(["OPS-1", "OPS-2"])] == ["OPS-1"]


@pytest.mark.parametrize("strict", [True, False])
def test_cloud_issue_errors(monkeypatch, strict: bool) -> None:
    jira = FakeJira(True).install(monkeypatch)
    jira.errors = {jira.issues["OPS-2"]["id"]}
    sync = jira.connector().sync

    # Asked alone, the failing key stays unknown and the absent one is gone.
    assert _gone(jira, "OPS-2", "OPS-9") == {"OPS-9"}
    if strict:
        with pytest.raises(IncompleteReadError), strict_reads():
            list(sync.fetch(["OPS-1", "OPS-2"]))
    else:
        assert [f.doc_id for f in sync.fetch(["OPS-1", "OPS-2"])] == ["OPS-1"]


@pytest.mark.parametrize(
    "status, body",
    [(404, b"<html>proxy</html>"), (403, {"errorMessages": ["no permission"]})],
)
def test_server_keeps_what_it_cannot_confirm(monkeypatch, status, body) -> None:
    jira = FakeJira(False).install(monkeypatch)
    jira.hook = lambda m, p, d: (status, body) if p == "issue/OPS-9" else None

    assert _gone(jira, "OPS-9") == set()


@pytest.mark.parametrize("path", ["search", "search/jql"])
def test_an_unreadable_listing_page_fails(jira: FakeJira, path: str) -> None:
    if (path == "search/jql") is not jira.cloud:
        pytest.skip("the other flavour's endpoint")

    def second_page(method: str, request: str, data: dict[str, Any]) -> Any:
        if data.get("startAt") or data.get("nextPageToken"):
            return 400, {"errorMessages": ["bad page"]}

    jira.hook = second_page

    with pytest.raises(requests.HTTPError, match="bad page"):
        _sync(jira, SyncState())


@pytest.mark.parametrize("repeat", ["token", "no token"])
def test_cloud_listing_that_cannot_finish_fails(monkeypatch, repeat: str) -> None:
    jira = FakeJira(True).install(monkeypatch)
    page = (
        {"issues": [], "nextPageToken": "again"}
        if repeat == "token"
        else {"issues": [], "isLast": False}
    )
    jira.hook = lambda m, p, d: (200, page) if p == "search/jql" else None

    with pytest.raises(IncompleteReadError):
        _sync(jira, SyncState())


def test_server_listing_that_repeats_a_page_fails(monkeypatch) -> None:
    jira = FakeJira(False).install(monkeypatch)
    jira.hook = lambda m, p, d: (
        (200, {"issues": [jira._issue("OPS-1")]}) if p == "search" else None
    )

    with pytest.raises(IncompleteReadError):
        _sync(jira, SyncState())


def test_a_vanished_project_is_refused(jira: FakeJira) -> None:
    for n in range(20):
        jira.add(f"WEB-{n}")
    state = _indexed(jira)
    jira.issues = {k: v for k, v in jira.issues.items() if k.startswith("OPS")}

    with pytest.raises(UnsafeDeletionError, match="WEB"):
        _sync(jira, state)


@pytest.mark.parametrize("status, complete", [(503, False), (404, True)])
def test_attachment_failures(monkeypatch, jira: FakeJira, status, complete) -> None:
    sync = jira.connector()._reader
    sync.include_attachments = True
    sync.fields = "summary,comment,updated,attachment"
    url = f"https://{jira.host}/secure/attachment/1/a.txt"
    attachment = {"filename": "a.txt", "content": url, "size": 3}
    original = jira._issue

    def with_attachment(key: str) -> dict[str, Any]:
        issue = original(key)
        issue["fields"]["attachment"] = [attachment]
        return issue

    jira._issue = with_attachment  # ty: ignore[invalid-assignment]

    async def get(self: Any, url: str, **_: Any) -> Any:
        import httpx

        return httpx.Response(status, request=httpx.Request("GET", url))

    monkeypatch.setattr("httpx.AsyncClient.get", get)
    jira.hook = lambda m, p, d: (status, {}) if p.startswith("/secure") else None
    connector = jira.connector()
    connector._reader.include_attachments = True
    connector._reader.fields = sync.fields

    (fetched,) = connector.sync.fetch(["OPS-1"])

    assert fetched.complete is complete


@pytest.mark.parametrize(
    "query, where",
    [
        ("project = A ORDER BY created", "project = A"),
        ('text ~ "order by date" order  by key', 'text ~ "order by date"'),
        ("ORDER BY key", ""),
        ("summary ~ 'x\\' order by y'", "summary ~ 'x\\' order by y'"),
    ],
)
def test_where_clause(query: str, where: str) -> None:
    assert where_clause(query) == where
