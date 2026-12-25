"""An in-memory Confluence answering ``requests.get``, Server or Cloud.

It reproduces what was seen on live Cloud sites: the deprecated v1 content reads
answer 410 (search, ``user/current`` and the attachment download do not), v2
``inline-comments`` answers 404 for commented pages, and a v2 ``downloadLink``
answers 401 to an API token.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

SERVER = "https://wiki.example.com/confluence"
CLOUD = "https://acme.atlassian.net"


@dataclass
class Comment:
    id: str
    body: str = "a comment"
    version: int = 1
    replies: list[Comment] = field(default_factory=list)


@dataclass
class Attachment:
    id: str
    title: str = "note.txt"
    version: int = 1
    data: bytes = b"attached"
    size: int | None = None


@dataclass
class Page:
    id: str
    title: str = "A page"
    body: str = "<p>body</p>"
    version: int = 1
    space: str = "ENG"
    ancestors: list[tuple[str, str]] = field(default_factory=list)
    comments: list[Comment] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    status: str = "current"
    type: str = "page"


class FakeConfluence:
    def __init__(self, *, cloud: bool, pages: list[Page] | None = None) -> None:
        self.cloud = cloud
        self.base_url = CLOUD if cloud else SERVER
        self.pages = {p.id: p for p in pages or []}
        self.page_size = 2
        self.nested_limit = 2
        self.user_type = "known"
        self.unindexed: set[str] = set()  # exist, but CQL does not return them
        self.out_of_query: set[str] = set()  # indexed, but the query excludes them
        self.unlisted: set[str] = set()  # match, but the whole listing drops them
        self.warnings: list[str] = []  # attached to every "id in" search
        self.searches: list[str] = []
        self.child_types = True  # whether search honours the childTypes expansion
        self.hidden_comments: set[str] = set()  # pages whose comments search omits
        self.gone_after_listing: set[str] = set()  # deleted while being listed
        self.reindex_after: str | None = None  # a CQL after which the index is empty
        self.failures: dict[str, int] = {}  # path suffix -> status
        self.requests: list[str] = []

    # --- transport -----------------------------------------------------------
    def get(self, url: str, params: dict | None = None, **_: Any) -> requests.Response:
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        query.update({k: str(v) for k, v in (params or {}).items()})
        root = urlsplit(self.base_url).path + ("/wiki" if self.cloud else "")
        assert parts.path.startswith(root + "/"), url
        path = parts.path[len(root) :]
        self.requests.append(path)
        response = requests.Response()
        response.url = url
        status, payload = self._route(path, query)
        for suffix, forced in self.failures.items():
            if path.endswith(suffix):
                status, payload = forced, {"message": "forced"}
        response.status_code = status
        response.reason = str(status)
        response._content = (
            payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        )
        return response

    def _route(self, path: str, query: dict) -> tuple[int, Any]:
        if path == "/rest/api/user/current":
            return 200, {"type": self.user_type}
        download = (
            r"/rest/api/content/\d+/child/attachment/(\w+)/download"
            if self.cloud
            else r"/download/(\w+)"
        )
        if match := re.fullmatch(download, path):
            for page in self.pages.values():
                for att in page.attachments:
                    if att.id == match[1]:
                        return 200, att.data
            return 404, {}
        if self.cloud and path.startswith("/download/"):
            return 401, {}
        if path == "/rest/api/content/search":
            cql = query["cql"]
            payload = self._search(path, query)
            if cql == self.reindex_after:
                self.unindexed |= set(self.pages)
            if not cql.startswith(("id in", "type=comment")) and "cursor" not in query:
                for page_id in self.gone_after_listing:
                    self.pages.pop(page_id, None)
            return 200, payload
        return self._v2(path, query) if self.cloud else self._v1(path, query)

    def _paged(self, path: str, query: dict, items: list, context: str = "") -> dict:
        start = int(query.get("cursor", 0))
        end = start + self.page_size
        payload: dict[str, Any] = {
            "results": items[start:end],
            "size": len(items[start:end]),
            "totalSize": 1,  # capped: nothing may stop on it
            "_links": {},
        }
        if end < len(items):
            nxt = urlencode({**query, "cursor": end})
            payload["_links"]["next"] = f"{context}{path}?{nxt}"
        return payload

    def _nested(self, items: list[dict], link: str) -> dict:
        payload: dict[str, Any] = {
            "results": items[: self.nested_limit],
            "size": len(items[: self.nested_limit]),
            "limit": self.nested_limit,
            "_links": {},
        }
        if len(items) > self.nested_limit:
            payload["_links"]["next"] = link
        return payload

    def _content(self, page: Page, expand: str) -> dict:
        content: dict[str, Any] = {
            "id": page.id,
            "type": page.type,
            "status": page.status,
            "title": page.title,
            "version": {"number": page.version, "when": "2026-01-01T00:00:00.000Z"},
            "space": {"key": page.space},
            "ancestors": [{"id": i, "title": t} for i, t in page.ancestors],
            "_links": {
                "self": f"{self.base_url}{'/wiki' if self.cloud else ''}"
                f"/rest/api/content/{page.id}",
                "webui": f"/spaces/{page.space}/pages/{page.id}",
            },
        }
        if "body.storage" in expand:
            content["body"] = {"storage": {"value": page.body}}
        children: dict[str, Any] = {}
        if "children.comment" in expand:
            children["comment"] = self._nested(
                [self._v1_comment(c) for c in page.comments], "/more"
            )
        if "children.attachment" in expand:
            children["attachment"] = self._nested(
                [self._v1_attachment(a) for a in page.attachments], "/more"
            )
        if children and not self.cloud:
            content["children"] = children
        if "childTypes" in expand and self.child_types:
            content["childTypes"] = {
                "comment": {"value": bool(page.comments)},
                "attachment": {"value": bool(page.attachments)},
            }
        return content

    def _search(self, path: str, query: dict) -> dict:
        found = [
            p
            for p in self.pages.values()
            if p.status == "current" and p.id not in self.unindexed
        ]
        cql = query["cql"]
        self.searches.append(cql)
        if match := re.fullmatch(r"type=comment and container=(\d+)", cql):
            return self._comment_search(path, query, match[1])
        by_id = re.fullmatch(r"id in \(([\d,]+)\)(?: and \((.+)\))?", cql)
        if by_id:
            found = [p for p in found if p.id in by_id[1].split(",")]
        if not by_id or by_id[2]:
            found = [p for p in found if p.id not in self.out_of_query]
        if not by_id:
            found = [p for p in found if p.id not in self.unlisted]
        items = [self._content(p, query.get("expand", "")) for p in found]
        payload = self._paged(path, query, items)
        if by_id and self.warnings:
            payload["warnings"] = self.warnings
        return payload

    def _comment_search(self, path: str, query: dict, page_id: str) -> dict:
        page = self.pages.get(page_id)
        items: list[dict] = []

        def add(comments: list[Comment], parents: list[dict]) -> None:
            for comment in comments:
                item = self._v1_comment(comment)
                item["ancestors"] = parents
                if "body.storage" not in query.get("expand", ""):
                    del item["body"]
                items.append(item)
                add(comment.replies, [*parents, {"id": comment.id, "type": "comment"}])

        if page and page_id not in self.hidden_comments | self.unindexed:
            add(page.comments, [])
        return self._paged(path, query, items[::-1])

    @staticmethod
    def _v1_comment(comment: Comment) -> dict:
        return {
            "id": comment.id,
            "version": {"number": comment.version},
            "body": {"storage": {"value": f"<p>{comment.body}</p>"}},
        }

    def _v1_attachment(self, att: Attachment) -> dict:
        return {
            "id": att.id,
            "title": att.title,
            "version": {"number": att.version},
            "extensions": {"fileSize": att.size or len(att.data)},
            "metadata": {"mediaType": "text/plain"},
            "_links": {"download": f"/download/{att.id}"},
        }

    def _v1(self, path: str, query: dict) -> tuple[int, Any]:
        match = re.fullmatch(r"/rest/api/content/(\d+)(/child/(\w+))?", path)
        page = self.pages.get(match[1]) if match else None
        if not match or page is None:
            return 404, {"message": "No content found"}
        if match[3] is None:
            if page.status != "current" and query.get("status") != "any":
                return 404, {"message": "No content found"}
            return 200, self._content(page, query.get("expand", ""))
        if match[3] == "attachment":
            items = [self._v1_attachment(a) for a in page.attachments]
        else:
            comments = page.comments
            if query.get("depth") == "all":
                comments = list(_walk(comments))
            items = [self._v1_comment(c) for c in comments]
        return 200, self._paged(path, query, items)

    def _v2(self, path: str, query: dict) -> tuple[int, Any]:
        if path.startswith("/rest/api/content/"):
            return 410, {"message": "This deprecated endpoint has been removed."}
        match = re.fullmatch(r"/api/v2/(page|blogpost)s/(\d+)(/[\w-]+)?", path)
        page = self.pages.get(match[2]) if match else None
        if not match or page is None or page.type != match[1]:
            return 404, {}
        if match[3] is None:
            wanted = query.get("status", "['current', 'archived']")
            if page.status not in wanted:
                return 404, {}
            return 200, {"id": page.id, "status": page.status}
        if match[3] != "/attachments":
            return 404, {}
        items = [
            {
                "id": a.id,
                "title": a.title,
                "mediaType": "text/plain",
                "fileSize": a.size or len(a.data),
                "version": {"number": a.version},
                "downloadLink": f"/download/{a.id}",
            }
            for a in page.attachments
        ]
        return 200, self._paged(path, query, items, context="/wiki")


def _walk(comments: list[Comment]):
    for comment in comments:
        yield comment
        yield from _walk(comment.replies)
