"""In-memory Notion workspace served through an ``httpx.MockTransport``."""

import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx

_EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)
_WORKSPACE_ID = "00000000-0000-0000-0000-0000000000aa"
_BOT_ID = "00000000-0000-0000-0000-0000000000bb"


class FakeNotion:
    def __init__(self) -> None:
        self.objects: dict[str, dict] = {}  # pages, databases and data sources
        self.markdown: dict[str, str] = {}
        self.comments: dict[str, list[dict]] = {}
        self.files: dict[str, bytes] = {}
        self.unknown: dict[str, list[str]] = {}  # markdown cut off at these blocks
        self.requests: list[httpx.Request] = []
        self.query_limit: int | None = None
        self.search_incomplete = False
        self.workspace_id: str | None = _WORKSPACE_ID
        self._unshared: set[str] = set()
        self._unsearchable: set[str] = set()
        self._failures: list[list] = []  # [path suffix, times, response or exception]
        self._ids = 0
        self._minutes = 0
        self.transport = httpx.MockTransport(self._handle)

    # -- building the workspace ----------------------------------------

    def _new_id(self) -> str:
        self._ids += 1
        return str(uuid.UUID(int=self._ids))

    def _now(self) -> str:
        self._minutes += 10
        at = _EPOCH + timedelta(minutes=self._minutes)
        return at.strftime("%Y-%m-%dT%H:%M:00.000Z")

    def _add(self, kind: str, id: str, parent: str | None, **fields) -> str:
        parent_ref: dict = {"type": "workspace", "workspace": True}
        if parent:
            key = f"{self.objects[parent]['object']}_id"
            parent_ref = {"type": key, key: parent}
        self.objects[id] = {
            "object": kind,
            "id": id,
            "parent": parent_ref,
            "url": f"https://www.notion.so/{id.replace('-', '')}",
            "last_edited_time": self._now(),
            "in_trash": False,
            **fields,
        }
        return id

    def add_page(self, title, *, parent=None, markdown="", properties=None) -> str:
        """Add a page; a data source id as ``parent`` makes it a database row."""
        id = self._add(
            "page",
            self._new_id(),
            parent,
            properties={"Name": _title(title), **(properties or {})},
        )
        self.markdown[id] = markdown
        return id

    def add_database(self, title, *, parent=None) -> tuple[str, str]:
        database = self._add(
            "database", self._new_id(), parent, title=_rich(title), data_sources=[]
        )
        source = self._add("data_source", self._new_id(), database, title=_rich(title))
        self.objects[database]["data_sources"] = [{"id": source, "name": title}]
        return database, source

    def add_block(self, kind, *, parent=None, markdown="", **payload) -> str:
        id = self._add("block", self._new_id(), parent, type=kind, **{kind: payload})
        self.markdown[id] = markdown
        return id

    def add_comment(self, page_id, text) -> None:
        self.comments.setdefault(page_id, []).append(
            {"object": "comment", "id": self._new_id(), "rich_text": _rich(text)}
        )

    def add_file(self, name, data: bytes) -> str:
        self.files[f"/{name}"] = data
        return f"https://file.notion.so/{name}?signature=secret"

    def edit(self, id, *, title=None, markdown=None, properties=None) -> None:
        obj = self.objects[id]
        if title is not None:
            obj["properties"]["Name"] = _title(title)
        if markdown is not None:
            self.markdown[id] = markdown
        obj.get("properties", {}).update(properties or {})
        obj["last_edited_time"] = self._now()

    def trash(self, id) -> None:
        self.objects[id]["in_trash"] = True

    def archive(self, id, flag="is_archived") -> None:
        self.objects[id][flag] = True

    def unshare(self, id) -> None:
        self._unshared.add(id)

    def hide_from_search(self, id) -> None:
        self._unsearchable.add(id)

    def fail(self, path, status=None, code=None, *, times=1, headers=None, exc=None):
        """Fail the next ``times`` requests whose path ends with ``path``."""
        outcome = exc or _error(status, code, headers)
        self._failures.append([path, times, outcome])

    # -- serving requests ----------------------------------------------

    def _visible(self, id: str) -> dict | None:
        return None if id in self._unshared else self.objects.get(id)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers["host"] == "file.notion.so":
            return httpx.Response(200, content=self.files[request.url.path])
        path = request.url.path.removeprefix("/v1/")
        for failure in self._failures:
            suffix, times, outcome = failure
            if times and path.endswith(suffix):
                failure[1] -= 1
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        body = json.loads(request.content) if request.content else {}
        params = {**dict(request.url.params), **body}
        parts = path.split("/")
        match parts:
            case ["users", "me"]:
                bot = {"workspace_id": self.workspace_id} if self.workspace_id else {}
                return _ok({"object": "user", "id": _BOT_ID, "bot": bot})
            case ["search"]:
                return self._search(params)
            case ["comments"]:
                return _page(self.comments.get(params["block_id"], []), params)

        obj = self._visible(parts[1])
        if obj is None:
            return _error(404, "object_not_found")
        match parts:
            case ["pages" | "databases" | "data_sources" | "blocks", _]:
                return _ok(obj)
            case ["pages", id, "markdown"]:
                return _ok(
                    {
                        "object": "page_markdown",
                        "id": id,
                        "markdown": self.markdown.get(id, ""),
                        "truncated": bool(self.unknown.get(id)),
                        "unknown_block_ids": self.unknown.get(id, []),
                    }
                )
            case ["pages", _, "properties", property_id]:
                prop = next(
                    p for p in obj["properties"].values() if p["id"] == property_id
                )
                items = [
                    {"object": "property_item", "type": "relation", "relation": r}
                    for r in prop["relation"]
                ]
                return _page(items, params)
            case ["data_sources", id, "query"]:
                return self._query(id, params)
        return _error(400, "invalid_request_url")

    def _search(self, params: dict) -> httpx.Response:
        wanted = params.get("filter", {}).get("value")
        hidden = self._unshared | self._unsearchable
        found = [
            obj
            for id, obj in self.objects.items()
            if id not in hidden
            and not obj["in_trash"]
            and obj["object"] in ((wanted,) if wanted else ("page", "data_source"))
        ]
        extra = {}
        if self.search_incomplete:
            extra["request_status"] = {"type": "incomplete"}
        return _page(found, params, **extra)

    def _query(self, source: str, params: dict) -> httpx.Response:
        rows = [
            obj
            for id, obj in self.objects.items()
            if obj["parent"].get("data_source_id") == source
            and id not in self._unshared
            and not obj["in_trash"]
        ]
        if "filter" in params:
            condition = dict(params["filter"])
            name = condition.pop("property", None)
            [(kind, test)] = condition.items()
            [(operator, value)] = test.items()
            if kind not in ("status", "select") or operator not in (
                "equals",
                "does_not_equal",
            ):
                return _error(400, "validation_error")
            if any(name not in row["properties"] for row in rows):
                return _error(400, "validation_error")
            rows = [
                row
                for row in rows
                if ((row["properties"][name][kind] or {}).get("name") == value)
                == (operator == "equals")
            ]
        limited = self.query_limit is not None and len(rows) > self.query_limit
        extra = {}
        if limited:
            rows = rows[: self.query_limit]
            extra["request_status"] = {
                "type": "incomplete",
                "incomplete_reason": "query_result_limit_reached",
            }
        return _page(rows, params, **extra)


def _rich(text: str) -> list[dict]:
    return [{"type": "text", "plain_text": text}]


def _title(text: str) -> dict:
    return {"id": "title", "type": "title", "title": _rich(text)}


def _ok(data: dict) -> httpx.Response:
    return httpx.Response(200, json=data)


def _error(status, code, headers=None) -> httpx.Response:
    body = {"object": "error", "status": status, "code": code, "message": f"{code}!"}
    return httpx.Response(status or 500, json=body, headers=headers)


def _page(items: list, params: dict, **extra) -> httpx.Response:
    start = int(params.get("start_cursor") or 0)
    end = start + int(params.get("page_size") or 100)
    return _ok(
        {
            "object": "list",
            "results": items[start:end],
            "has_more": end < len(items),
            "next_cursor": str(end) if end < len(items) else None,
            **extra,
        }
    )
