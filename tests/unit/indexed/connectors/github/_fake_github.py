"""A mutable GitHub behind the GraphQL wire: the real reader talks to it."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import httpx

_T0 = "2026-01-01T00:00:00Z"


def _page(nodes: list[Any], variables: dict, size: int) -> dict[str, Any]:
    start = int(variables.get("after") or 0)
    end = start + min(size, variables["first"])
    return {
        "nodes": nodes[start:end],
        "pageInfo": {"hasNextPage": end < len(nodes), "endCursor": str(end)},
    }


def _not_found(path: list[Any], data: Any) -> dict[str, Any]:
    return {"data": data, "errors": [{"type": "NOT_FOUND", "path": path}]}


class FakeGitHub:
    """Repositories, their issues and pull requests, and one Projects v2 board."""

    def __init__(self, *repos: str, project: str = "acme/1") -> None:
        self.repos: dict[str, str] = {r.casefold(): r for r in repos}
        self.items: dict[str, dict[str, Any]] = {}  # node id -> issue or PR
        self.project = project
        self.board: dict[str, dict[str, Any]] = {}  # item id -> board item
        self.page_size = 2
        self.viewer: str | None = "robin"
        self.renamed: dict[str, str] = {}  # old name -> new, casefolded
        self.moved: dict[tuple[str, int], str] = {}  # old address -> node id
        self.hidden: set[str] = set()  # node ids the listing skips
        self.forbidden: set[str] = set()  # node ids nodes() refuses
        self.broken_comments: set[str] = set()
        self.locked: set[str] = set()  # repositories answering FORBIDDEN
        self.project_items: Any = ...  # overrides ConfirmItem's memberships
        self.fetched: list[str] = []
        self.operations: list[str] = []

    # --- authoring -------------------------------------------------------------
    def add(
        self,
        repo: str,
        number: int,
        *,
        pr: bool = False,
        state: str = "OPEN",
        labels: tuple[str, ...] = (),
        comments: tuple[str, ...] = (),
        updated: str = _T0,
    ) -> str:
        self.repos.setdefault(repo.casefold(), repo)
        node_id = f"N{len(self.items) + 1}_{number}"
        self.items[node_id] = {
            "id": node_id,
            "repo": repo.casefold(),
            "number": number,
            "pr": pr,
            "state": state,
            "labels": list(labels),
            "comments": list(comments),
            "comment_updated": updated,
            "updatedAt": updated,
            "title": f"Title {number}",
            "body": f"Body of {number}",
        }
        return node_id

    def pin(self, node_id: str | None, *, fields: dict[str, str] | None = None) -> str:
        """Put an item (or, with ``None``, a new draft) on the board."""
        item_id = f"PVTI_{len(self.board) + 1}"
        self.board[item_id] = {
            "content": node_id,
            "updatedAt": _T0,
            "fields": dict(fields or {}),
            "archived": False,
            "redacted": False,
        }
        return item_id

    def delete(self, node_id: str) -> None:
        del self.items[node_id]
        for key in [k for k, v in self.board.items() if v["content"] == node_id]:
            del self.board[key]

    # --- rendering -------------------------------------------------------------
    def _node(self, item: dict[str, Any]) -> dict[str, Any]:
        repo = self.repos[item["repo"]]
        number = item["number"]
        kind = "PullRequest" if item["pr"] else "Issue"
        url = f"https://github.com/{repo}/issues/{number}"
        comments = [
            {"id": f"C{number}_{i}", "url": url, "author": None, "body": body}
            for i, body in enumerate(item["comments"])
        ]
        return {
            "__typename": kind,
            "id": item["id"],
            "number": number,
            "title": item["title"],
            "body": item["body"],
            "state": item["state"],
            ("prState" if item["pr"] else "issueState"): item["state"],
            "url": url,
            "updatedAt": item["updatedAt"],
            "createdAt": _T0,
            "author": {"login": "robin"},
            "repository": {
                "nameWithOwner": repo,
                "name": repo.split("/")[1],
                "owner": {"login": repo.split("/")[0]},
            },
            "labels": {"nodes": [{"name": n} for n in item["labels"]]},
            "comments": {
                "totalCount": len(comments),
                "nodes": [
                    {**c, "updatedAt": item["comment_updated"]} for c in comments
                ],
                "pageInfo": {
                    "hasNextPage": item["id"] in self.broken_comments,
                    "endCursor": "1",
                },
            },
        }

    def _board_node(self, item_id: str) -> dict[str, Any]:
        item = self.board[item_id]
        content: dict[str, Any] | None = None
        kind = "DRAFT_ISSUE"
        if item["redacted"]:
            kind = "REDACTED"
        elif item["content"] is None:
            content = {
                "__typename": "DraftIssue",
                "title": f"Draft {item_id}",
                "body": "Draft body",
                "createdAt": _T0,
                "updatedAt": item["updatedAt"],
            }
        else:
            content = self._node(self.items[item["content"]])
            kind = "PULL_REQUEST" if self.items[item["content"]]["pr"] else "ISSUE"
        return {
            "id": item_id,
            "type": kind,
            "updatedAt": item["updatedAt"],
            "isArchived": item["archived"],
            "content": content,
            "fieldValues": {
                "nodes": [
                    {"name": value, "field": {"name": name}}
                    for name, value in item["fields"].items()
                ]
            },
        }

    def _project_ref(self) -> dict[str, Any]:
        owner, number = self.project.split("/")
        return {"number": int(number), "owner": {"login": owner}}

    def _resolve(self, variables: dict[str, Any]) -> str:
        repo = f"{variables['owner']}/{variables['name']}".casefold()
        return self.renamed.get(repo, repo)

    def _refused(self, variables: dict[str, Any]) -> dict[str, Any]:
        return {
            "data": {"repository": None},
            "errors": [{"type": "FORBIDDEN", "path": ["repository"]}],
        }

    # --- the wire --------------------------------------------------------------
    def respond(self, query: str, v: dict[str, Any]) -> dict[str, Any]:
        operation = query.split("query ", 1)[1].split("(")[0].split("{")[0].strip()
        self.operations.append(operation)
        if "name" in v and self._resolve(v) in self.locked:
            return self._refused(v)
        if operation == "Viewer":
            return {"data": {"viewer": {"login": self.viewer}}}
        if operation in ("IssueTokens", "PullRequestTokens"):
            repo = self._resolve(v)
            if repo not in self.repos:
                return _not_found(["repository"], {"repository": None})
            pr = operation == "PullRequestTokens"
            nodes = [
                self._node(i)
                for i in self.items.values()
                if i["repo"] == repo
                and i["pr"] == pr
                and i["id"] not in self.hidden
                and (not v.get("states") or i["state"] in v["states"])
                and (not v.get("labels") or set(v["labels"]) & set(i["labels"]))
            ]
            key = "pullRequests" if pr else "issues"
            return {"data": {"repository": {key: _page(nodes, v, self.page_size)}}}
        if operation.startswith("ProjectTokens"):
            nodes = [
                self._board_node(k)
                for k, item in self.board.items()
                if not item["archived"] and item["content"] not in self.hidden
            ]
            board = {"items": _page(nodes, v, self.page_size)}
            return {"data": {"organization": {"projectV2": board}}}
        if operation == "Nodes":
            data, errors = [], []
            for index, node_id in enumerate(v["ids"]):
                self.fetched.append(node_id)
                if node_id in self.forbidden:
                    data.append(None)
                    errors.append({"type": "FORBIDDEN", "path": ["nodes", index]})
                elif node_id in self.items:
                    data.append(self._node(self.items[node_id]))
                elif node_id in self.board:
                    data.append(
                        {"__typename": "ProjectV2Item", **self._board_node(node_id)}
                    )
                else:
                    data.append(None)
                    errors.append({"type": "NOT_FOUND", "path": ["nodes", index]})
            payload: dict[str, Any] = {"data": {"nodes": data}}
            if errors:
                payload["errors"] = errors
            return payload
        if operation == "CommentPage":
            return _not_found(["node"], {"node": None})
        if operation == "RepositoryProbe":
            repo = self._resolve(v)
            if repo not in self.repos:
                return _not_found(["repository"], {"repository": None})
            return {"data": {"repository": {"nameWithOwner": self.repos[repo]}}}
        if operation == "PullRequestProbe":
            repo = self._resolve(v)
            found_prs = [
                {"number": i["number"]}
                for i in self.items.values()
                if i["repo"] == repo and i["pr"] and i["id"] not in self.forbidden
            ]
            return {"data": {"repository": {"pullRequests": {"nodes": found_prs[:1]}}}}
        if operation == "ConfirmItem":
            repo = self._resolve(v)
            if repo not in self.repos:
                return _not_found(["repository"], {"repository": None})
            found = next(
                (
                    i
                    for i in self.items.values()
                    if i["repo"] == repo and i["number"] == v["number"]
                ),
                None,
            )
            repository: dict[str, Any] = {"nameWithOwner": self.repos[repo]}
            found = found or self.items.get(self.moved.get((repo, v["number"]), ""))
            if found is None or found["id"] in self.forbidden:
                repository["issueOrPullRequest"] = None
                return _not_found(
                    ["repository", "issueOrPullRequest"], {"repository": repository}
                )
            on = [
                {"isArchived": b["archived"], "project": self._project_ref()}
                for b in self.board.values()
                if b["content"] == found["id"] and not b["archived"]
            ]
            repository["issueOrPullRequest"] = {
                **self._node(found),
                "projectItems": {"nodes": on, "pageInfo": {"hasNextPage": False}},
            }
            if self.project_items is not ...:
                repository["issueOrPullRequest"]["projectItems"] = self.project_items
            return {"data": {"repository": repository}}
        if operation == "ConfirmDraft":
            if v["id"] not in self.board:
                return _not_found(["node"], {"node": None})
            node = self._board_node(v["id"])
            return {"data": {"node": {**node, "project": self._project_ref()}}}
        raise AssertionError(f"unmocked operation {operation}")

    @contextmanager
    def installed(self) -> Generator[FakeGitHub]:
        async def handle(_transport: Any, request: httpx.Request) -> httpx.Response:
            body = json.loads(await request.aread())
            payload = self.respond(body["query"], body["variables"] or {})
            return httpx.Response(200, json=payload, request=request)

        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", handle):
            yield self
