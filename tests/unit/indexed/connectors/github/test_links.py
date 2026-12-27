"""Link graph data recorded by the GitHub reader and converter."""

import copy
from unittest.mock import patch

import httpx
import pytest

from indexed.connectors.github import github_graphql_reader as reader_module
from indexed.connectors.github import queries
from indexed.connectors.github.github_document_converter import GitHubDocumentConverter
from indexed.connectors.github.github_graphql_reader import (
    GitHubGraphQLError,
    GitHubGraphQLReader,
)
from indexed.connectors.github.links import document_links

from ._fakes import FakeAsyncClient, FakeResponse

pytestmark = pytest.mark.unit

_MERGE = "a" * 40
_SHA = "b" * 40
_URL = "https://GitHub.com/O/R/pull/472/"


def _connection(nodes: list, *, more: bool = False) -> dict:
    return {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": "c"}}


def _pr(*, more: bool = False, **overrides) -> dict:
    node = {
        "id": "PR_472",
        "number": 472,
        "title": "Fix retries",
        "body": "Follow-up to #5, see PAY-7.",
        "state": "MERGED",
        "url": _URL,
        "updatedAt": "2026-12-01T00:00:00Z",
        "author": {"login": "robin"},
        "labels": {"nodes": []},
        "comments": _connection(
            [
                {
                    "id": "C1",
                    "url": f"{_URL}#issuecomment-1",
                    "author": {"login": "sam"},
                    "body": "Same as other/lib#9.",
                }
            ]
        ),
        "merged": True,
        "baseRefName": "main",
        "mergeCommit": {"oid": _MERGE},
        "commits": _connection([{"commit": {"oid": _SHA}}], more=more),
        "files": _connection([{"path": "src/Retry.py"}], more=more),
        "closingIssuesReferences": _connection(
            [{"number": 470, "repository": {"nameWithOwner": "O/Other"}}], more=more
        ),
    }
    node.update(overrides)
    return node


def _reader(**options) -> GitHubGraphQLReader:
    settings = {
        "graphql_url": "https://api.github.com/graphql",
        "token": "t",
        "host": "github.com",
        "repos": [("O", "R")],
        "project": None,
        "state": "all",
        "labels": None,
        "include_pull_requests": True,
        "include_comments": True,
    }
    return GitHubGraphQLReader(**{**settings, **options})


def _read(
    pr: dict,
    *,
    repos: bool = True,
    project: bool = False,
    wrap: str | None = None,
    retries: int = 3,
) -> list[dict]:
    source = pr

    def router(body: dict) -> FakeResponse:
        query = body["query"]
        pr = copy.deepcopy(source)
        if "projectV2" in query:
            content = {
                **pr,
                "__typename": "PullRequest",
                "repository": {"owner": {"login": "O"}, "name": "R"},
            }
            item = {"id": "PVTI_1", "fieldValues": {"nodes": []}, "content": content}
            draft = {
                "id": "PVTI_2",
                "fieldValues": {"nodes": []},
                "content": {
                    "__typename": "DraftIssue",
                    "title": "Idea",
                    "body": "Relates to #5 and PAY-7",
                    "updatedAt": "2026-12-02T00:00:00Z",
                },
            }
            data = {"projectV2": {"items": _connection([item, draft])}}
            return FakeResponse(200, {"data": {"organization": data}})
        name = "pullRequests" if "query PullRequests" in query else "issues"
        nodes = [pr] if name == "pullRequests" else []
        return FakeResponse(200, {"data": {"repository": {name: _connection(nodes)}}})

    reader = _reader(
        repos=[("O", "R")] if repos else [],
        project=("O", 1) if project else None,
        number_of_retries=retries,
    )
    wire = _refuse_links(wrap, router) if wrap else router
    with patch("httpx.AsyncClient", lambda **kw: FakeAsyncClient(wire)):
        return list(reader.read_all_documents())


def _targets(links: dict, relation: str) -> list[str]:
    return [r["target"] for r in links["refs"] if r["relation"] == relation]


def test_api_fields_become_references():
    (raw,) = _read(_pr())
    (converted,) = GitHubDocumentConverter().convert(raw)
    links = converted["links"]

    assert links["node"] == {
        "id": "item|github.com/o/r|472",
        "title": "Fix retries",
        "state": "merged",
        "url": _URL,
        "updated_at": "2026-12-01T00:00:00Z",
    }
    assert links["keys"] == ["url||https://github.com/O/R/pull/472"]
    assert links["truncated"] == []
    assert {r["source"] for r in links["refs"]} == {"item|github.com/o/r|472"}
    assert _targets(links, "closes") == ["item|github.com/o/other|470"]
    assert _targets(links, "merged_as") == [f"commit||{_MERGE}"]
    assert _targets(links, "contains_commit") == [f"commit||{_SHA}"]
    assert _targets(links, "changes_path") == ["file|github.com/o/r|src/Retry.py"]
    assert _targets(links, "mentions") == [
        "item|github.com/o/r|5",
        "ticket||PAY-7",
        "item|github.com/other/lib|9",
    ]
    proofs = {r["target"]: r["proof"] for r in links["refs"]}
    assert proofs["item|github.com/o/other|470"] == {
        "kind": "api",
        "field": "closingIssuesReferences",
        "locator": _URL,
        "quote": "",
        "truncated": False,
    }
    assert proofs[f"commit||{_MERGE}"]["field"] == "mergeCommit"
    assert proofs["item|github.com/o/r|5"]["field"] == "body"
    assert proofs["item|github.com/o/r|5"]["quote"] == "Follow-up to #5, see PAY-7."
    comment = proofs["item|github.com/other/lib|9"]
    assert (comment["field"], comment["locator"]) == (
        "comments",
        f"{_URL}#issuecomment-1",
    )


def test_unmerged_pr_has_no_merge_commit():
    (raw,) = _read(_pr(state="OPEN", merged=False, mergeCommit=None))
    links = document_links(raw, "github.com")

    assert links["node"]["state"] == "open"
    assert _targets(links, "merged_as") == []


def test_truncation_is_marked():
    (raw,) = _read(_pr(more=True))
    raw["commentsTruncated"] = True

    assert document_links(raw, "github.com")["truncated"] == [
        "closingIssuesReferences",
        "comments",
        "commits",
        "files",
    ]


def test_duplicate_repo_and_project_documents_keep_links():
    both, draft = _read(_pr(), project=True)
    (alone,) = _read(_pr())
    project_only = _read(_pr(), repos=False, project=True)[0]

    expected = document_links(alone, "github.com")
    assert document_links(both, "github.com") == expected
    assert document_links(project_only, "github.com")["refs"] == expected["refs"]
    assert draft["host"] == "github.com"


def test_draft_is_an_unknown_url_node():
    draft = _read(_pr(), repos=False, project=True)[1]
    links = document_links(draft, "github.com")

    assert links["node"]["id"] == "url||project:PVTI_2"
    assert links["node"]["state"] == "unknown"
    assert links["keys"] == []
    # A draft has no repository, so a bare number must stay unresolved.
    assert _targets(links, "mentions") == ["item||5", "ticket||PAY-7"]


def test_enterprise_host_names_the_nodes():
    (raw,) = _read(_pr(url="https://GHE.example.com/O/R/pull/472"))
    links = document_links(raw, "GHE.example.com")

    assert links["node"]["id"] == "item|ghe.example.com/o/r|472"
    assert _targets(links, "closes") == ["item|ghe.example.com/o/other|470"]


def test_enterprise_draft_cross_repo_mention_stays_on_its_host():
    draft = _read(_pr(), repos=False, project=True)[1]
    draft["body"] = "See org/lib#9 and #5"
    links = document_links(draft, "ghe.example.com")

    assert _targets(links, "mentions") == [
        "item|ghe.example.com/org/lib|9",
        "item||5",
    ]


def test_renamed_repo_is_named_by_the_document_url():
    (raw,) = _read(_pr(url="https://github.com/O/Renamed/pull/472"))
    links = document_links(raw, "github.com")

    assert links["node"]["id"] == "item|github.com/o/renamed|472"
    assert _targets(links, "changes_path") == ["file|github.com/o/renamed|src/Retry.py"]
    assert "item|github.com/o/renamed|5" in _targets(links, "mentions")


def test_copies_differing_in_case_are_one_document():
    def copy(doc_id: str) -> dict:
        return {"id": doc_id, "kind": "issue", "project_fields": {}}

    merged = GitHubGraphQLReader._merge_documents([copy("o/r#1"), copy("O/R#1")])

    assert [d["id"] for d in merged] == ["o/r#1"]


def test_draft_ids_differing_in_case_stay_apart():
    drafts = [{"id": i, "kind": "draft"} for i in ("project:Ab", "project:aB")]

    assert len(GitHubGraphQLReader._merge_documents(drafts)) == 2


def test_null_connection_is_marked_truncated():
    (raw,) = _read(_pr(files=None, commits=None, closingIssuesReferences=None))

    assert document_links(raw, "github.com")["truncated"] == [
        "closingIssuesReferences",
        "commits",
        "files",
    ]


def test_title_references_are_recorded():
    (raw,) = _read(_pr(title="Retry fix (#12)", body="", comments=_connection([])))
    (ref,) = [
        r
        for r in document_links(raw, "github.com")["refs"]
        if r["relation"] == "mentions"
    ]

    assert ref["target"] == "item|github.com/o/r|12"
    assert (ref["proof"]["field"], ref["proof"]["quote"]) == (
        "title",
        "Retry fix (#12)",
    )


def test_links_leave_chunks_unchanged():
    (raw,) = _read(_pr())
    bare = {k: v for k, v in raw.items() if k != "host"}
    converter = GitHubDocumentConverter()

    (with_links,) = converter.convert(raw)
    (without,) = converter.convert(bare)

    assert "links" not in without
    assert with_links["chunks"] == without["chunks"]
    assert with_links["text"] == without["text"]


@pytest.mark.parametrize(
    "query",
    [
        queries.PULL_REQUESTS_QUERY,
        queries.PULL_REQUESTS_QUERY_NO_COMMENTS,
        queries.PROJECT_ITEMS_QUERY,
        queries.PROJECT_ITEMS_QUERY_NO_COMMENTS,
        queries.PROJECT_ITEMS_QUERY_USER,
        queries.PROJECT_ITEMS_QUERY_USER_NO_COMMENTS,
    ],
)
def test_every_pr_query_asks_for_link_fields(query):
    for selection in (
        "merged",
        "baseRefName",
        "mergeCommit { oid }",
        "commits(first: 100)",
        "files(first: 100)",
        "closingIssuesReferences(first: 50)",
    ):
        assert selection in query
    assert query.count("{") == query.count("}")


def test_no_comment_variants_still_drop_comments():
    for query in (
        queries.PULL_REQUESTS_QUERY_NO_COMMENTS,
        queries.PROJECT_ITEMS_QUERY_NO_COMMENTS,
        queries.PROJECT_ITEMS_QUERY_USER_NO_COMMENTS,
    ):
        assert "comments(" not in query


def test_draft_proof_locates_the_document() -> None:
    draft = _read(_pr(), repos=False, project=True)[1]
    links = document_links(draft, "github.com")

    assert {r["proof"]["locator"] for r in links["refs"]} == {"project:PVTI_2"}


_LINK_NAMES = ["closingIssuesReferences", "commits", "files", "mergeCommit"]


def _refuse_links(failure: str, inner):
    """Fail every query that asks for the pull request link fields."""

    def router(body: dict):
        if "closingIssuesReferences" not in body["query"]:
            response = inner(body)
            for data in response.json()["data"].values():
                _strip(data)
            return response
        if failure == "timeout":
            raise httpx.ReadTimeout("slow")
        if failure == "server":
            return FakeResponse(502, {})
        return FakeResponse(200, {"errors": [{"type": failure, "message": "no"}]})

    return router


def _strip(value) -> None:
    """Drop what a query without the link fields would not be sent."""
    if isinstance(value, dict):
        for key in ("merged", "mergeCommit", *_LINK_NAMES):
            value.pop(key, None)
        for item in value.values():
            _strip(item)
    elif isinstance(value, list):
        for item in value:
            _strip(item)


@pytest.mark.parametrize(
    "failure",
    ["INSUFFICIENT_SCOPES", "MAX_NODE_LIMIT_EXCEEDED", "server", "timeout"],
)
@pytest.mark.parametrize("project", [False, True])
def test_failing_link_fields_do_not_stop_indexing(failure: str, project: bool) -> None:
    with patch.object(reader_module.logger, "warning") as warning:
        documents = _read(
            _pr(), repos=not project, project=project, wrap=failure, retries=1
        )

    raw = next(d for d in documents if d["kind"] == "pull_request")
    links = document_links(raw, "github.com")
    assert links["truncated"] == _LINK_NAMES
    assert {r["relation"] for r in links["refs"]} == {"mentions"}
    assert any("link fields" in str(call) for call in warning.call_args_list)


def test_a_copy_with_link_fields_wins_over_one_without() -> None:
    whole = {"id": "o/r#1", "kind": "pull_request", "files": _connection([])}
    bare = {"id": "O/R#1", "kind": "pull_request", "files": None, "linksOmitted": True}

    for pair in ([bare, whole], [whole, bare]):
        (merged,) = GitHubGraphQLReader._merge_documents(pair)
        assert merged["files"] == _connection([])
        assert "linksOmitted" not in merged


def test_an_error_without_the_link_fields_is_still_raised() -> None:
    def router(body: dict) -> FakeResponse:
        return FakeResponse(200, {"errors": [{"type": "FORBIDDEN", "message": "no"}]})

    reader = _reader()
    with patch("httpx.AsyncClient", lambda **kw: FakeAsyncClient(router)):
        with pytest.raises(GitHubGraphQLError):
            list(reader.read_all_documents())


def test_a_spent_rate_limit_keeps_the_link_fields() -> None:
    queries_sent: list[str] = []

    def router(body: dict) -> FakeResponse:
        queries_sent.append(body["query"])
        return FakeResponse(429, {})

    reader = _reader(number_of_retries=1)
    with patch("httpx.AsyncClient", lambda **kw: FakeAsyncClient(router)):
        with pytest.raises(GitHubGraphQLError):
            list(reader.read_all_documents())

    pulls = [q for q in queries_sent if "query PullRequests" in q]
    assert all("closingIssuesReferences" in q for q in pulls)
