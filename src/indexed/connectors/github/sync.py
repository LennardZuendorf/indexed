"""Partial sync for GitHub: list change tokens, fetch by node id, confirm gone.

One listing covers the configured repositories and the board together, so an item
is only a deletion candidate when neither returns it. See
``indexed.protocols.sync`` for the obligations.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from indexed.protocols import Fetched, Listing
from indexed.utils.strict_reads import IncompleteReadError, fail_if_strict

from . import queries
from .github_graphql_reader import (
    GitHubGraphQLError,
    _is_node_not_found,
    _is_organization_not_found,
    _link_query_recoverable,
)
from .link_fallback import post_link_query

if TYPE_CHECKING:
    import httpx

    from .github_graphql_reader import GitHubGraphQLReader

# nodes(ids:) accepts 100; smaller batches keep the comment selection cheap.
_FETCH_BATCH = 50
_DRAFT_PREFIX = "project:"
_ITEM_ID = re.compile(r"(?P<owner>[^/#]+)/(?P<name>[^/#]+)#(?P<number>\d+)\Z")


@dataclass
class _Item:
    """What the listing learnt about one issue, pull request or draft."""

    node_id: str
    updated: str
    content: dict[str, Any]
    aliases: list[str] = field(default_factory=list)
    board: dict[str, Any] | None = None

    @property
    def draft(self) -> bool:
        return self.board is not None and self.content.get("number") is None

    def token(self, fields: dict[str, str]) -> str:
        comments = self.content.get("comments") or {}
        rendered = [
            fields,
            sorted(
                n["name"] for n in (self.content.get("labels") or {}).get("nodes") or []
            ),
            comments.get("totalCount"),
            [n["updatedAt"] for n in comments.get("nodes") or []],
        ]
        digest = hashlib.sha256(
            json.dumps(rendered, sort_keys=True).encode()
        ).hexdigest()[:16]
        return f"{self.updated}|{(self.board or {}).get('updatedAt', '')}|{digest}"


def _is_repository_not_found(error: GitHubGraphQLError) -> bool:
    return any(
        e.get("type") == "NOT_FOUND" and e.get("path") == ["repository"]
        for e in error.errors or []
    )


def _is_item_not_found(error: GitHubGraphQLError) -> bool:
    return any(
        e.get("type") == "NOT_FOUND"
        and e.get("path") == ["repository", "issueOrPullRequest"]
        for e in error.errors or []
    )


@dataclass
class _Session:
    """One client and its request limit; calling it posts a query."""

    reader: "GitHubGraphQLReader"
    client: "httpx.AsyncClient"
    semaphore: asyncio.Semaphore

    async def __call__(self, query: str, variables: dict) -> dict:
        return await self.reader._post_graphql(
            self.client, self.semaphore, query, variables
        )


def _is_forbidden(error: GitHubGraphQLError) -> bool:
    errors = error.errors or []
    return bool(errors) and all(e.get("type") == "FORBIDDEN" for e in errors)


class GitHubSync:
    """:class:`indexed.protocols.SourceSync` over one :class:`GitHubGraphQLReader`.

    ``fetch`` and ``confirm_gone`` use what the last ``listing`` saw.
    """

    def __init__(self, reader: "GitHubGraphQLReader") -> None:
        self._reader = reader
        self._repos = {f"{o}/{n}".casefold() for o, n in reader._repos}
        self._missing: set[str] = set()
        self._items: dict[str, _Item] = {}
        self._redacted = False  # the board showed items the token cannot read

    # ------------------------------------------------------------------
    # SourceSync
    # ------------------------------------------------------------------

    def listing(self, known: Set[str]) -> Listing:
        return self._run(lambda call: self._list(call, known))

    def fetch(self, ids: Sequence[str]) -> Iterable[Fetched]:
        return self._run(lambda call: self._fetch(call, ids))

    def confirm_gone(
        self, ids: Sequence[str], *, absent_since: Mapping[str, datetime]
    ) -> set[str]:
        return self._run(lambda call: self._confirm(call, ids))

    def container_of(self, doc_id: str, url: str) -> str | None:
        if doc_id.startswith(_DRAFT_PREFIX):
            return self._board_container()
        match = _ITEM_ID.match(doc_id)
        return f"{match['owner']}/{match['name']}".casefold() if match else None

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def _run(self, work: Callable[[_Session], Awaitable[Any]]) -> Any:
        """Run ``work`` over one client."""

        async def main() -> Any:
            async with self._reader._client() as client:
                semaphore = asyncio.Semaphore(self._reader._max_concurrent_requests)
                return await work(_Session(self._reader, client, semaphore))

        return asyncio.run(main())

    async def _pages(
        self,
        call: _Session,
        query: str,
        variables: dict,
        connection: Callable[[dict], dict | None],
    ) -> list[dict]:
        """Every node of a connection; a page that cannot be followed raises."""
        nodes: list[dict] = []
        after: str | None = None
        seen: set[str] = set()
        while True:
            data = await call(
                query,
                {**variables, "first": self._reader._page_size, "after": after},
            )
            page = connection(data)
            if page is None or any(node is None for node in page["nodes"]):
                raise IncompleteReadError("GitHub: a listing page is incomplete")
            nodes.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                return nodes
            after = page["pageInfo"]["endCursor"]
            if not after or after in seen:
                raise IncompleteReadError("GitHub: a listing cursor did not move")
            seen.add(after)

    # ------------------------------------------------------------------
    # Listing
    # ------------------------------------------------------------------

    async def _list(self, call: _Session, known: Set[str]) -> Listing:
        data = await call(queries.VIEWER_QUERY, {})
        if not (data.get("viewer") or {}).get("login"):
            raise IncompleteReadError("GitHub: the token has no identity")

        repos = await asyncio.gather(
            *(self._list_repo(call, o, n) for o, n in self._reader._repos)
        )
        self._missing = {
            f"{o}/{n}".casefold()
            for (o, n), nodes in zip(self._reader._repos, repos)
            if nodes is None
        }

        by_node: dict[str, _Item] = {}
        for (owner, name), nodes in zip(self._reader._repos, repos):
            for node in nodes or []:
                item = by_node.setdefault(
                    node["id"], _Item(node["id"], node["updatedAt"], node)
                )
                self._alias(item, f"{owner}/{name}#{node['number']}")
        redacted = self._add_board(by_node, await self._list_board(call))

        indexed: dict[str, list[str]] = {}
        for doc_id in sorted(known):
            indexed.setdefault(doc_id.casefold(), []).append(doc_id)

        self._items, items, containers = {}, {}, {}
        for item in by_node.values():
            fields = self._reader._extract_field_values(item.board or {})
            ids = [i for a in item.aliases for i in indexed.get(a.casefold(), [])]
            for doc_id in dict.fromkeys(ids or item.aliases[:1]):
                self._items[doc_id] = item
                items[doc_id] = item.token(fields)
                container = self.container_of(doc_id, "")
                if container:
                    containers[doc_id] = container

        self._redacted = bool(redacted)
        unsure = set(known) & redacted
        unsure |= await self._unreadable(call, set(known) - set(items))
        return Listing(
            items=items,
            containers=containers,
            unsure=frozenset(unsure),
            missing=frozenset(self._missing),
        )

    @staticmethod
    def _alias(item: _Item, doc_id: str) -> None:
        if doc_id.casefold() not in (a.casefold() for a in item.aliases):
            item.aliases.append(doc_id)

    async def _list_repo(
        self, call: _Session, owner: str, name: str
    ) -> list[dict] | None:
        """The selected issues and pull requests; ``None`` if the repo is gone."""
        reader = self._reader
        variables = {"owner": owner, "name": name, "labels": reader._labels or None}

        def connection(key: str) -> Callable[[dict], dict | None]:
            return lambda data: (data.get("repository") or {}).get(key)

        try:
            nodes = await self._pages(
                call,
                queries.issue_tokens_query(reader._include_comments),
                {**variables, "states": reader._graphql_states()},
                connection("issues"),
            )
            if reader._include_pull_requests:
                nodes += await self._pages(
                    call,
                    queries.pull_request_tokens_query(reader._include_comments),
                    {**variables, "states": reader._graphql_pr_states()},
                    connection("pullRequests"),
                )
        except GitHubGraphQLError as exc:
            if not _is_repository_not_found(exc):
                raise
            return None
        return nodes

    async def _list_board(self, call: _Session) -> list[dict]:
        if self._reader._project is None:
            return []
        login, number = self._reader._project
        variables = {"login": login, "number": number}
        kind = "organization"
        probe = queries.project_tokens_query(kind, False)
        try:
            data = await call(probe, {**variables, "first": 1, "after": None})
        except GitHubGraphQLError as exc:
            if not _is_organization_not_found(exc):
                raise
            data = {}
        if data.get(kind) is None:
            kind = "user"

        def connection(data: dict) -> dict:
            board = (data.get(kind) or {}).get("projectV2")
            if board is None:
                raise GitHubGraphQLError(
                    404,
                    f"Projects v2 board {login}/{number} was not found or is not "
                    "accessible with the configured token.",
                )
            return board["items"]

        return await self._pages(
            call,
            queries.project_tokens_query(kind, self._reader._include_comments),
            variables,
            connection,
        )

    def _add_board(self, by_node: dict[str, _Item], board: list[dict]) -> set[str]:
        """Merge the board into ``by_node``; return the ids of redacted items."""
        redacted: set[str] = set()
        for node in board:
            content = node.get("content")
            if node.get("type") == "REDACTED" or content is None:
                redacted.add(f"{_DRAFT_PREFIX}{node['id']}")
            elif content.get("__typename") == "DraftIssue":
                item = _Item(node["id"], content["updatedAt"], content, board=node)
                item.aliases.append(f"{_DRAFT_PREFIX}{node['id']}")
                by_node[node["id"]] = item
            else:
                item = by_node.setdefault(
                    content["id"],
                    _Item(content["id"], content["updatedAt"], content),
                )
                item.board = node
                repo = content["repository"]["nameWithOwner"]
                self._alias(item, f"{repo}#{content['number']}")
        return redacted

    async def _unreadable(self, call: _Session, ids: set[str]) -> set[str]:
        """The ids in repositories outside the settings that cannot be read."""
        by_repo: dict[tuple[str, str], list[str]] = {}
        for doc_id in sorted(ids):
            match = _ITEM_ID.match(doc_id)
            if match and self.container_of(doc_id, "") not in self._repos:
                by_repo.setdefault((match["owner"], match["name"]), []).append(doc_id)
        unreadable: set[str] = set()
        for (owner, name), doc_ids in by_repo.items():
            try:
                await call(
                    queries.REPOSITORY_PROBE_QUERY, {"owner": owner, "name": name}
                )
            except GitHubGraphQLError as exc:
                if not (_is_repository_not_found(exc) or _is_forbidden(exc)):
                    raise
                unreadable.update(doc_ids)
        return unreadable

    def _board_container(self) -> str | None:
        if self._reader._project is None:
            return None
        login, number = self._reader._project
        return f"{_DRAFT_PREFIX}{login}/{number}".casefold()

    # ------------------------------------------------------------------
    # Fetch
    # ------------------------------------------------------------------

    async def _fetch(self, call: _Session, ids: Sequence[str]) -> list[Fetched]:
        wanted: dict[str, list[str]] = {}
        for doc_id in ids:
            wanted.setdefault(self._items[doc_id].node_id, []).append(doc_id)
        node_ids = list(wanted)
        query = queries.nodes_query(self._reader._include_comments)
        fetched: list[Fetched] = []
        for start in range(0, len(node_ids), _FETCH_BATCH):
            batch = node_ids[start : start + _FETCH_BATCH]
            for node_id, node in zip(batch, await self._nodes(call, query, batch)):
                if node is None:
                    continue
                for doc_id in wanted[node_id]:
                    item = self._items[doc_id]
                    document = self._document(doc_id, item, node)
                    if document is None:
                        continue
                    await self._reader._complete_comment_pages(
                        call.client, call.semaphore, [document]
                    )
                    complete = not document.pop("_incomplete", False)
                    token = None
                    if node.get("linksOmitted"):
                        document["linksOmitted"] = True
                        # Never equal to a listed one: the next update asks again.
                        listed = item.token(
                            self._reader._extract_field_values(item.board or {})
                        )
                        token = f"{listed}|links-omitted"
                    fetched.append(Fetched(doc_id, document, complete, token))
        return fetched

    async def _nodes(
        self, call: _Session, query: str, ids: list[str]
    ) -> list[dict | None]:
        """One batch; ``None`` for a node that is gone or cannot be read."""

        async def post(query: str, variables: dict) -> dict:
            try:
                return {"data": await call(query, variables), "errors": []}
            except GitHubGraphQLError as exc:
                errors = exc.errors or []
                paths = [e.get("path") or [None] for e in errors]
                # With the link fields, an error below a node may be theirs.
                linked = query != queries.without_link_fields(query)
                if exc.data is None or any(
                    p[0] != "nodes" or (linked and len(p) > 2) for p in paths
                ):
                    raise
                return {"data": exc.data, "errors": errors}

        answer, omitted = await post_link_query(
            post, query, {"ids": ids}, _link_query_recoverable
        )
        errors = answer["errors"]
        nodes = answer["data"]["nodes"]
        gone = {
            e["path"][1]
            for e in errors
            if e.get("type") == "NOT_FOUND" and len(e["path"]) == 2
        }
        # An error below a node leaves it half read, so it counts as unreadable.
        broken = {e["path"][1] for e in errors if len(e["path"]) > 1} - gone
        for index, node in enumerate(nodes):
            if index in broken or (node is None and index not in gone):
                fail_if_strict(f"GitHub: could not read item {ids[index]}")
                nodes[index] = None
            elif omitted and node and node["__typename"] == "PullRequest":
                node["linksOmitted"] = True
        return nodes

    def _document(self, doc_id: str, item: _Item, node: dict) -> dict | None:
        """The raw document, or ``None`` if the node is no longer that item."""
        reader = self._reader
        fields = reader._extract_field_values(item.board or {})
        if item.draft:
            content = node.get("content") or {}
            if content.get("__typename") != "DraftIssue":
                return None
            document = reader._project_item_to_document(
                {"id": item.node_id, "content": content}
            )
            assert document is not None
        else:
            listed = item.content["repository"]["nameWithOwner"]
            if node["repository"]["nameWithOwner"].casefold() != listed.casefold():
                return None  # moved since the listing
            node = {**node, "state": node.get("issueState") or node.get("prState")}
            owner, _, name = listed.partition("/")
            kind = "pull_request" if node["__typename"] == "PullRequest" else "issue"
            document = reader._issue_to_document(owner, name, node, kind=kind)
        document["id"] = doc_id
        document["project_fields"] = fields
        return document

    # ------------------------------------------------------------------
    # Confirmation
    # ------------------------------------------------------------------

    async def _confirm(self, call: _Session, ids: Sequence[str]) -> set[str]:
        answers = await asyncio.gather(*(self._is_gone(call, i) for i in ids))
        return {doc_id for doc_id, gone in zip(ids, answers) if gone}

    def _is_board(self, project: dict | None) -> bool:
        if self._reader._project is None or not project:
            return False
        login, number = self._reader._project
        owner = (project.get("owner") or {}).get("login") or ""
        return project.get("number") == number and owner.casefold() == login.casefold()

    async def _is_gone(self, call: _Session, doc_id: str) -> bool:
        if doc_id.startswith(_DRAFT_PREFIX):
            return await self._is_draft_gone(call, doc_id.removeprefix(_DRAFT_PREFIX))
        match = _ITEM_ID.match(doc_id)
        if match is None:
            return False
        repo = f"{match['owner']}/{match['name']}".casefold()
        variables = {
            "owner": match["owner"],
            "name": match["name"],
            "number": int(match["number"]),
        }
        query = queries.confirm_item_query(self._reader._project is not None)
        try:
            data = await call(query, variables)
        except GitHubGraphQLError as exc:
            if _is_item_not_found(exc):
                return await self._not_found_is_gone(call, repo, variables)
            if _is_forbidden(exc) and repo not in self._repos:
                return False
            if not _is_repository_not_found(exc):
                raise
            if repo in self._missing:
                return True
            if repo in self._repos:
                raise IncompleteReadError(
                    f"GitHub: '{repo}' disappeared during the update"
                ) from None
            # Lost access looks the same as deleted: redacted, so unsure.
            return False
        repository = data["repository"]
        found = repository["issueOrPullRequest"]
        if found is None:
            return False
        home = found["repository"]["nameWithOwner"]
        if (
            home.casefold() != repository["nameWithOwner"].casefold()
            or found["number"] != variables["number"]
        ):
            return True  # transferred
        current = f"{home}#{found['number']}"
        if current.casefold() != doc_id.casefold():
            # Renamed repository: gone only if listed under its new name.
            listed = {i.casefold() for i in self._items}
            if current.casefold() in listed:
                return True
        if self._reader._project is not None and self._may_be_on_board(found):
            return False
        return repo not in self._repos or not self._matches_filters(found)

    def _may_be_on_board(self, found: dict) -> bool:
        """``False`` only if every membership was seen and none is this board."""
        memberships = found.get("projectItems")
        if memberships is None or memberships["pageInfo"]["hasNextPage"]:
            return True
        return any(
            m is None
            or m.get("project") is None
            or (not m["isArchived"] and self._is_board(m["project"]))
            for m in memberships["nodes"]
        )

    async def _not_found_is_gone(
        self, call: _Session, repo: str, variables: dict
    ) -> bool:
        """With redacted items about, "not found" may only mean "not allowed"."""
        if not self._redacted:
            return True
        if repo not in self._repos:
            return False
        if self._reader._include_pull_requests:
            return True  # the listing has just read this repository's pull requests
        # The id may be a pull request's: trust it only if those can be read.
        try:
            data = await call(
                queries.PULL_REQUEST_PROBE_QUERY,
                {"owner": variables["owner"], "name": variables["name"]},
            )
        except GitHubGraphQLError as exc:
            if not _is_forbidden(exc):
                raise
            return False
        pulls = (data.get("repository") or {}).get("pullRequests") or {}
        return any(pulls.get("nodes") or [])

    def _matches_filters(self, found: dict) -> bool:
        """Whether the repository query still selects this item."""
        reader = self._reader
        if found["__typename"] == "PullRequest":
            if not reader._include_pull_requests:
                return False
            state, states = found["prState"], reader._graphql_pr_states()
        else:
            state, states = found["issueState"], reader._graphql_states()
        if states is not None and state not in states:
            return False
        if not reader._labels:
            return True
        # Any one label is enough to keep it: erring towards keeping is safe.
        wanted = {label.casefold() for label in reader._labels}
        return any(n["name"].casefold() in wanted for n in found["labels"]["nodes"])

    async def _is_draft_gone(self, call: _Session, item_id: str) -> bool:
        try:
            data = await call(queries.CONFIRM_DRAFT_QUERY, {"id": item_id})
        except GitHubGraphQLError as exc:
            if _is_node_not_found(exc):
                return True
            raise
        node = data.get("node")
        if not node or node.get("type") == "REDACTED":
            return False
        if node["isArchived"] or not self._is_board(node.get("project")):
            return True
        return node["type"] != "DRAFT_ISSUE"  # converted to an issue


__all__ = ["GitHubSync"]
