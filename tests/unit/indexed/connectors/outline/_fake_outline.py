"""A fake Outline server answered at the transport, with the real API's semantics.

Modelled on ``server/routes/api`` of outline/outline: offset pages without a
``total``, 404 ``not_found``, 403 ``authorization_error``, and ``documents.info``
still answering for archived, unpublished and trashed documents.
"""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import httpx
import requests
from requests.adapters import HTTPAdapter

URL = "https://outline.test"
SCOPE_MESSAGE = "API key does not have access to this resource"


class FakeOutline:
    def __init__(self, *collections: str) -> None:
        self.collections = list(collections or ["col-a"])
        self.docs: dict[str, dict[str, Any]] = {}
        self.hidden: set[str] = set()  # a listing misses them (paging shift)
        self.forbidden: set[str] = set()  # documents.info: 403
        self.allowed_methods: set[str] | None = None  # a scoped API key
        self.attachments: dict[str, list[dict[str, str]]] = {}
        self.overrides: dict[str, list[tuple[int, Any, dict[str, str]]]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def add(self, doc_id: str, collection: str = "col-a", **fields: Any) -> None:
        self.docs[doc_id] = {
            "id": doc_id,
            "title": f"Title {doc_id}",
            "text": f"Body of {doc_id}.",
            "url": f"/doc/{doc_id}",
            "collectionId": collection,
            "createdAt": f"2026-01-01T00:00:00.{len(self.docs):03d}Z",
            "updatedAt": "2026-02-01T00:00:00.000Z",
            "publishedAt": "2026-01-02T00:00:00.000Z",
            "archivedAt": None,
            "deletedAt": None,
            **fields,
        }

    def edit(self, doc_id: str, text: str) -> None:
        self.docs[doc_id].update(text=text, updatedAt="2026-03-01T00:00:00.000Z")

    def fail(
        self,
        method: str,
        status: int,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        times: int = 1,
    ) -> None:
        """Answer the next ``times`` calls of ``method`` with this instead."""
        queue = self.overrides.setdefault(method, [])
        queue.extend([(status, payload, headers or {})] * times)

    def requested(self, method: str) -> list[dict[str, Any]]:
        return [body for name, body in self.calls if name == method]

    def fetched(self) -> list[str]:
        return [body["id"] for body in self.requested("documents.info")]

    # ------------------------------------------------------------------

    def answer(
        self, path: str, body: dict[str, Any]
    ) -> tuple[int, Any, dict[str, str]]:
        method = path.rsplit("/", 1)[-1]
        self.calls.append((method, body))
        if self.overrides.get(method):
            return self.overrides[method].pop(0)
        if self.allowed_methods is not None and method not in self.allowed_methods:
            return _error(403, "authorization_error", SCOPE_MESSAGE)
        if method == "auth.info":
            return 200, {"data": {"user": {"id": "u1"}, "team": {"id": "t1"}}}, {}
        if method == "collections.list":
            return _page([{"id": c} for c in self.collections], body)
        if method == "documents.list":
            rows = sorted(
                (d for i, d in self.docs.items() if self._listed(i, d, body)),
                key=lambda d: d[body.get("sort", "updatedAt")],
                reverse=body.get("direction", "DESC") == "DESC",
            )
            return _page([dict(d) for d in rows], body)
        if method == "documents.info":
            doc = self.docs.get(body["id"])
            if body["id"] in self.forbidden:
                return _error(403, "authorization_error", "Authorization error")
            if doc is None:
                return _error(404, "not_found", "Resource not found")
            return 200, {"data": dict(doc)}, {}
        if method == "attachments.list":
            return _page(self.attachments.get(body["documentId"], []), body)
        if method == "attachments.redirect":
            return 200, b"attached words", {"content-type": "text/plain"}
        return _error(404, "not_found", "Resource not found")

    def _listed(self, doc_id: str, doc: dict, body: dict) -> bool:
        return (
            doc_id not in self.hidden
            and doc_id not in self.forbidden
            and str(doc["collectionId"]).lower() == body["collectionId"].lower()
            and bool(doc["publishedAt"])
            and not doc["archivedAt"]
            and not doc["deletedAt"]
        )

    @contextmanager
    def installed(self) -> Generator["FakeOutline"]:
        def send(_adapter: Any, prepared: Any, **_: Any) -> requests.Response:
            status, payload, headers = self.answer(
                prepared.path_url.split("?")[0], json.loads(prepared.body or b"{}")
            )
            response = requests.Response()
            response.status_code = status
            response.url = prepared.url
            response.headers.update(headers)
            response._content = _encode(payload)
            return response

        async def handle(_transport: Any, request: httpx.Request) -> httpx.Response:
            content = await request.aread()
            status, payload, headers = self.answer(
                request.url.path, json.loads(content or b"{}")
            )
            return httpx.Response(
                status, content=_encode(payload), headers=headers, request=request
            )

        with (
            patch.object(HTTPAdapter, "send", send),
            patch.object(httpx.AsyncHTTPTransport, "handle_async_request", handle),
        ):
            yield self


def _encode(payload: Any) -> bytes:
    if isinstance(payload, bytes):
        return payload
    return b"" if payload is None else json.dumps(payload).encode()


def _error(status: int, code: str, message: str) -> tuple[int, Any, dict[str, str]]:
    return status, {"ok": False, "error": code, "message": message}, {}


def _page(rows: list, body: dict) -> tuple[int, Any, dict[str, str]]:
    offset, limit = int(body.get("offset", 0)), int(body.get("limit", 25))
    if limit > 100:
        return _error(400, "invalid_request", "Pagination limit is too large")
    page = rows[offset : offset + limit]
    return 200, {"data": page, "pagination": {"offset": offset, "limit": limit}}, {}
