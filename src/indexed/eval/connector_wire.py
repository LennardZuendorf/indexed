"""Mocked Jira / Confluence / Outline / GitHub / Notion / Slack APIs, at the wire.

The connector suite has to measure what a user's index really contains, so
nothing inside a connector is stubbed: the readers build their own requests,
paginate and authenticate, and only the *transport* is replaced. ``requests``
(``atlassian.Jira`` included) funnels through ``HTTPAdapter.send``, the async
readers through ``httpx.AsyncHTTPTransport`` and the Notion SDK and Slack reader
through ``httpx.HTTPTransport``, so three patches cover every connector and a
request nobody mocked raises instead of reaching the network.

Records are authored once in Markdown (``eval/connectors/corpus/<source>.md``)
and rendered here into each API's own body format: ADF for Jira Cloud, wiki text
for Jira Server, storage XHTML for Confluence, Markdown for Outline, GitHub and
Notion, mrkdwn for Slack.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

#: Below every reader's own batch size, so each run exercises real pagination.
PAGE_SIZE = 5

HOSTS = {
    "jira": "jira.harbor.example",
    "jiraCloud": "harbor-pay.atlassian.net",
    "confluence": "wiki.harbor.example",
    "confluenceCloud": "harbor-eng.atlassian.net",
    "outline": "outline.harbor.example",
    "github": "api.github.com",
    "notion": "api.notion.com",
    "slack": "slack.com",
}

#: The channels the Slack corpus ids name, plus ones the reader has to page past.
SLACK_CHANNELS = {
    **{f"C0OTHER{n}": f"other-{n}" for n in range(PAGE_SIZE)},
    "C0DEPOTFLR": "depot-floor",
    "C0ITHELPDK": "it-help",
    "C0SOCIALCL": "social",
}

_RECORD = re.compile(r"^=== (?P<id>\S+) \| (?P<title>.+)$", re.MULTILINE)
_COMMENT = re.compile(r"^--- comment (?P<author>\S+)$", re.MULTILINE)
_ATTRIBUTE = re.compile(r"^@(?P<key>\w+) (?P<value>.+)$")
_INLINE_CODE = re.compile(r"`([^`]+)`")


@dataclass(frozen=True)
class Record:
    """One authored document, before it is rendered into an API's shape."""

    id: str
    title: str
    body: str
    updated: str
    comments: Tuple[Tuple[str, str], ...] = ()
    attributes: Dict[str, str] = field(default_factory=dict)


def parse_records(text: str) -> List[Record]:
    """Parse a corpus file: ``=== id | title``, ``@key value`` lines, body, comments."""
    heads = list(_RECORD.finditer(text))
    if not heads:
        raise ValueError("no '=== <id> | <title>' records found")
    records: List[Record] = []
    for position, head in enumerate(heads):
        end = heads[position + 1].start() if position + 1 < len(heads) else len(text)
        lines = text[head.end() : end].strip("\n").split("\n")
        attributes: Dict[str, str] = {}
        while lines and (match := _ATTRIBUTE.match(lines[0])):
            attributes[match["key"]] = match["value"]
            lines.pop(0)
        body, *rest = _COMMENT.split("\n".join(lines))
        records.append(
            Record(
                id=head["id"],
                title=head["title"].strip(),
                body=body.strip(),
                updated=attributes["updated"],
                comments=tuple(
                    (author, reply.strip())
                    for author, reply in zip(rest[::2], rest[1::2])
                ),
                attributes=attributes,
            )
        )
    return records


# ── Markdown → each API's body format ──────────────────────────────────────


def _blocks(markdown: str) -> List[Tuple[str, Any]]:
    """The Markdown subset the corpus uses, as ``(kind, payload)`` blocks."""
    blocks: List[Tuple[str, Any]] = []
    for part in re.split(r"\n\s*\n", markdown.strip()):
        lines = part.split("\n")
        if heading := re.match(r"(#+) (.+)", lines[0]):
            blocks.append(("heading", (len(heading[1]), heading[2])))
        elif all(re.match(r"- ", line) for line in lines):
            blocks.append(("bulletList", [line[2:] for line in lines]))
        elif all(line.startswith("|") for line in lines):
            rows = [[c.strip() for c in line.strip("|").split("|")] for line in lines]
            blocks.append(("table", [rows[0], *rows[2:]]))
        else:
            blocks.append(("paragraph", " ".join(lines)))
    return blocks


def _adf_inline(text: str) -> List[Dict[str, Any]]:
    nodes: List[Dict[str, Any]] = []
    for index, piece in enumerate(_INLINE_CODE.split(text)):
        if piece:
            node: Dict[str, Any] = {"type": "text", "text": piece}
            if index % 2:
                node["marks"] = [{"type": "code"}]
            nodes.append(node)
    return nodes


def to_adf(markdown: str) -> Dict[str, Any]:
    """Atlassian Document Format, the shape Jira Cloud's v3 API returns."""

    def paragraph(text: str) -> Dict[str, Any]:
        return {"type": "paragraph", "content": _adf_inline(text)}

    content: List[Dict[str, Any]] = []
    for kind, payload in _blocks(markdown):
        if kind == "heading":
            content.append(
                {
                    "type": "heading",
                    "attrs": {"level": payload[0]},
                    "content": _adf_inline(payload[1]),
                }
            )
        elif kind == "bulletList":
            items = [{"type": "listItem", "content": [paragraph(i)]} for i in payload]
            content.append({"type": "bulletList", "content": items})
        elif kind == "paragraph":
            content.append(paragraph(payload))
        else:
            raise ValueError(f"no ADF rendering for a {kind} block")
    return {"type": "doc", "version": 1, "content": content}


def to_wiki(markdown: str) -> str:
    """Jira Server wiki markup: ``{{code}}`` and ``h2.`` headings."""
    text = _INLINE_CODE.sub(r"{{\1}}", markdown)
    return re.sub(r"^(#+) ", lambda m: f"h{len(m[1])}. ", text, flags=re.MULTILINE)


def to_storage(markdown: str) -> str:
    """Confluence storage-format XHTML."""

    def inline(text: str) -> str:
        return _INLINE_CODE.sub(r"<code>\1</code>", html.escape(text, quote=False))

    out: List[str] = []
    for kind, payload in _blocks(markdown):
        if kind == "heading":
            out.append(f"<h{payload[0]}>{inline(payload[1])}</h{payload[0]}>")
        elif kind == "bulletList":
            items = "".join(f"<li>{inline(item)}</li>" for item in payload)
            out.append(f"<ul>{items}</ul>")
        elif kind == "table":
            rows = "".join(
                "<tr>" + "".join(f"<td>{inline(cell)}</td>" for cell in row) + "</tr>"
                for row in payload
            )
            out.append(f"<table><tbody>{rows}</tbody></table>")
        else:
            out.append(f"<p>{inline(payload)}</p>")
    return "".join(out)


# ── the API handlers ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class WireRequest:
    """One outgoing request, independent of the HTTP client that built it."""

    method: str
    url: str
    authorized: bool
    body: Dict[str, Any]

    @property
    def path(self) -> str:
        return urlsplit(self.url).path

    def param(self, name: str, default: str = "") -> str:
        return parse_qs(urlsplit(self.url).query).get(name, [default])[0]


class UnmockedRequestError(RuntimeError):
    """A connector asked for something the suite does not serve."""


def _window(records: List[Record], start: int) -> List[Record]:
    return records[start : start + PAGE_SIZE]


def _jira_issue(record: Record, host: str, render: Callable[[str], Any]) -> Dict:
    comments = [
        {"author": {"displayName": author}, "body": render(body)}
        for author, body in record.comments
    ]
    return {
        "key": record.id,
        "self": f"https://{host}/rest/api/2/issue/{record.id}",
        "fields": {
            "summary": record.title,
            "updated": record.updated,
            "description": render(record.body),
            "comment": {"comments": comments},
        },
    }


def _jira_server(request: WireRequest, records: List[Record]) -> Optional[Dict]:
    if request.path != "/rest/api/2/search":
        return None
    start = int(request.param("startAt", "0"))
    issues = [_jira_issue(r, HOSTS["jira"], to_wiki) for r in _window(records, start)]
    return {"issues": issues, "startAt": start, "total": len(records)}


def _jira_cloud(request: WireRequest, records: List[Record]) -> Optional[Dict]:
    if request.path == "/rest/api/3/search/approximate-count":
        return {"count": len(records)}
    if request.path != "/rest/api/3/search/jql":
        return None
    start = int(request.body.get("nextPageToken") or 0)
    window = _window(records, start)
    page: Dict[str, Any] = {
        "issues": [_jira_issue(r, HOSTS["jiraCloud"], to_adf) for r in window]
    }
    if start + len(window) < len(records):
        page["nextPageToken"] = str(start + len(window))
    return page


def _confluence_page(record: Record, base: str) -> Dict[str, Any]:
    ancestors = record.attributes.get("path", "").split(" -> ")
    replies = [
        {"body": {"storage": {"value": to_storage(b)}}} for _, b in record.comments
    ]
    return {
        "id": record.id,
        "title": record.title,
        "ancestors": [{"title": title} for title in ancestors if title],
        "body": {"storage": {"value": to_storage(record.body)}},
        "version": {"when": record.updated},
        "_links": {
            "self": f"{base}/rest/api/content/{record.id}",
            "webui": f"/pages/{record.id}",
        },
        "children": {"comment": {"size": len(replies), "results": replies}},
    }


def _confluence_comments(request: WireRequest, records: List[Record], prefix: str):
    match = re.fullmatch(
        re.escape(prefix) + r"/rest/api/content/(\d+)/child/comment", request.path
    )
    if match is None:
        return None
    record = next(r for r in records if r.id == match[1])
    return _confluence_page(record, "")["children"]["comment"]


def _confluence_server(request: WireRequest, records: List[Record]) -> Optional[Dict]:
    if request.path != "/rest/api/content/search":
        return _confluence_comments(request, records, "")
    start = int(request.param("start", "0"))
    base = f"https://{HOSTS['confluence']}"
    pages = [_confluence_page(r, base) for r in _window(records, start)]
    return {"results": pages, "totalSize": len(records)}


def _confluence_cloud(request: WireRequest, records: List[Record]) -> Optional[Dict]:
    if request.path != "/wiki/rest/api/search":
        return _confluence_comments(request, records, "/wiki")
    start = int(request.param("cursor") or request.param("start", "0"))
    base = f"https://{HOSTS['confluenceCloud']}/wiki"
    window = _window(records, start)
    page: Dict[str, Any] = {
        "results": [{"content": _confluence_page(r, base)} for r in window],
        "totalSize": len(records),
        "_links": {},
    }
    if start + len(window) < len(records):
        page["_links"]["next"] = f"/rest/api/search?cursor={start + len(window)}"
    return page


def _outline(request: WireRequest, records: List[Record]) -> Optional[Dict]:
    def paged(data: List[Dict[str, Any]], total: int) -> Dict[str, Any]:
        return {"data": data, "pagination": {"total": total}}

    def document(record: Record) -> Dict[str, Any]:
        return {
            "id": record.id,
            "title": record.title,
            "text": record.body,
            "url": f"https://{HOSTS['outline']}/doc/{record.id}",
            "updatedAt": record.updated,
        }

    if request.path == "/api/collections.list":
        return paged([{"id": "handbook"}], 1)
    if request.path == "/api/documents.list":
        window = _window(records, int(request.body.get("offset", 0)))
        stubs = [{"id": r.id, "updatedAt": r.updated} for r in window]
        return paged(stubs, len(records))
    if request.path == "/api/documents.info":
        wanted = request.body["id"]
        return {"data": next(document(r) for r in records if r.id == wanted)}
    if request.path == "/api/attachments.list":
        return paged([], 0)
    return None


def _github_link_fields(record: Record) -> Dict[str, Any]:
    """The pull-request fields the link graph reads, from ``@merged``,
    ``@commits``, ``@files`` and ``@closes owner/repo#N`` (comma separated)."""

    def listed(key: str) -> List[str]:
        return [v for v in record.attributes.get(key, "").split(", ") if v]

    def connection(nodes: List[Dict]) -> Dict[str, Any]:
        return {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}

    merge = record.attributes.get("merged")
    closes = [ref.split("#") for ref in listed("closes")]
    return {
        "merged": bool(merge),
        "baseRefName": "main",
        "mergeCommit": {"oid": merge} if merge else None,
        "commits": connection([{"commit": {"oid": o}} for o in listed("commits")]),
        "files": connection([{"path": p} for p in listed("files")]),
        "closingIssuesReferences": connection(
            [
                {"number": int(number), "repository": {"nameWithOwner": repo}}
                for repo, number in closes
            ]
        ),
    }


def _github(request: WireRequest, records: List[Record]) -> Optional[Dict]:
    query = request.body.get("query", "")
    if request.path != "/graphql":
        return None
    # ``!N`` marks a pull request in the corpus; GitHub addresses both as ``#N``.
    if "query PullRequests" in query:
        name, separator, route = "pullRequests", "!", "pull"
    elif "query Issues" in query:
        name, separator, route = "issues", "#", "issues"
    else:
        return None
    chosen = [record for record in records if separator in record.id]
    start = int((request.body.get("variables") or {}).get("after") or 0)

    def node(record: Record) -> Dict[str, Any]:
        repo, number = record.id.split(separator)
        url = f"https://github.com/{repo}/{route}/{number}"
        labels = record.attributes.get("labels", "").split(", ")
        links = _github_link_fields(record) if route == "pull" else {}
        return {
            **links,
            "id": f"NODE_{number}",
            "number": int(number),
            "title": record.title,
            "body": record.body,
            "state": record.attributes.get("state", "OPEN"),
            "url": url,
            "updatedAt": record.updated,
            "createdAt": record.updated,
            "author": {"login": record.attributes.get("author", "robin")},
            "labels": {"nodes": [{"name": label} for label in labels if label]},
            "comments": {
                "nodes": [
                    {
                        "id": f"C_{number}_{index}",
                        "url": f"{url}#issuecomment-{number}{index}",
                        "author": {"login": author},
                        "body": body,
                        "createdAt": record.updated,
                    }
                    for index, (author, body) in enumerate(record.comments)
                ],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            },
        }

    window = _window(chosen, start)
    end = start + len(window)
    connection = {
        "nodes": [node(record) for record in window],
        "pageInfo": {"hasNextPage": end < len(chosen), "endCursor": str(end)},
    }
    return {"data": {"repository": {name: connection}}}


_NOTION_DATABASE = "b2000000-0000-4000-8000-0000000000db"
_NOTION_DATA_SOURCE = "b2000000-0000-4000-8000-0000000000d5"


def _rich_text(text: str) -> List[Dict[str, str]]:
    return [{"type": "text", "plain_text": text}]


def _notion_object(kind: str, id: str, parent: Tuple[str, Any], **fields: Any) -> Dict:
    key, value = parent
    return {
        "object": kind,
        "id": id,
        "parent": {"type": key, key: value},
        "url": f"https://www.notion.so/{id.replace('-', '')}",
        "in_trash": False,
        **fields,
    }


def _notion_page(record: Record) -> Dict[str, Any]:
    """A page; ``@database`` makes it a row, ``@parent`` a subpage."""
    title = {"id": "title", "type": "title", "title": _rich_text(record.title)}
    properties: Dict[str, Any] = {"Name": title}
    parent: Tuple[str, Any] = ("workspace", True)
    if "database" in record.attributes:
        parent = ("data_source_id", _NOTION_DATA_SOURCE)
        status = {"name": record.attributes["status"]}
        category = _rich_text(record.attributes["category"])
        properties["Status"] = {"id": "st", "type": "status", "status": status}
        properties["Category"] = {
            "id": "ca",
            "type": "rich_text",
            "rich_text": category,
        }
    elif "parent" in record.attributes:
        parent = ("page_id", record.attributes["parent"])
    return _notion_object(
        "page",
        record.id,
        parent,
        last_edited_time=record.updated,
        properties=properties,
    )


def _notion(request: WireRequest, records: List[Record]) -> Optional[Dict]:
    def paged(items: List[Any]) -> Dict[str, Any]:
        start = int(
            request.body.get("start_cursor") or request.param("start_cursor", "0")
        )
        end = start + len(items[start : start + PAGE_SIZE])
        return {
            "results": items[start:end],
            "has_more": end < len(items),
            "next_cursor": str(end) if end < len(items) else None,
        }

    name = next(r.attributes["database"] for r in records if "database" in r.attributes)
    database = _notion_object(
        "database",
        _NOTION_DATABASE,
        ("workspace", True),
        title=_rich_text(name),
        data_sources=[{"id": _NOTION_DATA_SOURCE}],
    )
    source = _notion_object(
        "data_source",
        _NOTION_DATA_SOURCE,
        ("database_id", _NOTION_DATABASE),
        title=_rich_text(name),
    )
    pages = {r.id: _notion_page(r) for r in records}
    match request.path.removeprefix("/v1/").split("/"):
        case ["users", "me"]:
            return {"object": "user", "id": "harbor-bot", "bot": {}}
        case ["search"]:
            return paged([*pages.values(), source])
        case ["data_sources", id, "query"] if id == _NOTION_DATA_SOURCE:
            return paged([pages[r.id] for r in records if "database" in r.attributes])
        case ["data_sources", id] if id == _NOTION_DATA_SOURCE:
            return source
        case ["databases", id] if id == _NOTION_DATABASE:
            return database
        case ["pages", id]:
            return pages.get(id)
        case ["pages", id, "markdown"] if request.param("markdown_version") == "v2":
            body = next((r.body for r in records if r.id == id), None)
            return None if body is None else {"markdown": body, "truncated": False}
        case ["comments"]:
            record = next(r for r in records if r.id == request.param("block_id"))
            return paged(
                [{"rich_text": _rich_text(text)} for _, text in record.comments]
            )
    return None


def _slack_user(name: str) -> str:
    return f"U{name.upper()}"


def _slack_thread(record: Record) -> List[Dict[str, Any]]:
    """The root and its replies; the record id is ``slack:<channel>:<root ts>``."""
    root = record.id.rsplit(":", 1)[1]
    seconds, fraction = root.split(".")
    said = [(record.attributes["author"], f"{record.title}\n{record.body}")]
    messages: List[Dict[str, Any]] = [
        {
            "ts": f"{int(seconds) + 60 * index}.{fraction}",
            "thread_ts": root,
            "user": _slack_user(author),
            "text": html.escape(text, quote=False),
        }
        for index, (author, text) in enumerate([*said, *record.comments])
    ]
    if record.comments:
        messages[0]["reply_count"] = len(record.comments)
    return messages


def _slack(request: WireRequest, records: List[Record]) -> Optional[Dict]:
    def paged(key: str, items: List[Any]) -> Dict[str, Any]:
        start = int(request.param("cursor", "0"))
        end = start + min(PAGE_SIZE, int(request.param("limit", str(PAGE_SIZE))))
        more = end < len(items)
        return {
            "ok": True,
            key: items[start:end],
            "has_more": more,
            "response_metadata": {"next_cursor": str(end) if more else ""},
        }

    def channel(id: str) -> Dict[str, Any]:
        return {"id": id, "name": SLACK_CHANNELS[id], "is_member": True}

    threads = {record.id: _slack_thread(record) for record in records}
    prefix = f"slack:{request.param('channel')}:"
    match request.path.removeprefix("/api/"):
        case "auth.test":
            return {"ok": True, "url": "https://harbor.slack.com/"}
        case "conversations.list":
            return paged("channels", [channel(id) for id in SLACK_CHANNELS])
        case "conversations.info" if request.param("channel") in SLACK_CHANNELS:
            return {"ok": True, "channel": channel(request.param("channel"))}
        case "conversations.history":
            roots = [t[0] for id, t in threads.items() if id.startswith(prefix)]
            roots.sort(key=lambda message: float(message["ts"]), reverse=True)
            return paged("messages", roots)
        case "conversations.replies":
            thread = threads.get(prefix + request.param("ts"))
            if thread is None:
                return None
            page = paged("messages", thread[1:])
            page["messages"] = [thread[0], *page["messages"]]
            return page
        case "users.info":
            id = request.param("user")
            name = id.removeprefix("U").lower()
            return {"ok": True, "user": {"id": id, "profile": {"display_name": name}}}
    return None


_HANDLERS: Dict[str, Callable[[WireRequest, List[Record]], Optional[Dict]]] = {
    "jira": _jira_server,
    "jiraCloud": _jira_cloud,
    "confluence": _confluence_server,
    "confluenceCloud": _confluence_cloud,
    "outline": _outline,
    "github": _github,
    "notion": _notion,
    "slack": _slack,
}


class MockApis:
    """Every remote source's API over one parsed corpus directory."""

    def __init__(self, corpus_dir: Path) -> None:
        self.records = {
            source: parse_records((corpus_dir / f"{source}.md").read_text("utf-8"))
            for source in HOSTS
        }
        self.requests: Dict[str, int] = dict.fromkeys(HOSTS, 0)
        self._source_of = {host: source for source, host in HOSTS.items()}

    def respond(self, request: WireRequest) -> Dict[str, Any]:
        """The JSON body for one request; unknown hosts and paths raise."""
        source = self._source_of.get(urlsplit(request.url).hostname or "")
        payload = _HANDLERS[source](request, self.records[source]) if source else None
        if source is None or payload is None:
            raise UnmockedRequestError(f"{request.method} {request.url}")
        if not request.authorized:
            raise UnmockedRequestError(f"unauthenticated request to {request.url}")
        self.requests[source] += 1
        return payload

    @contextmanager
    def installed(self) -> Generator["MockApis", None, None]:
        """Serve ``requests`` and ``httpx`` from this corpus while active."""
        from unittest.mock import patch

        import httpx
        import requests
        from requests.adapters import HTTPAdapter

        def send(_adapter: Any, prepared: Any, **_: Any) -> requests.Response:
            payload = self.respond(
                WireRequest(
                    method=prepared.method,
                    url=prepared.url,
                    authorized="Authorization" in prepared.headers,
                    body=_json_body(prepared.body),
                )
            )
            response = requests.Response()
            response.status_code = 200
            response.url = prepared.url
            response.request = prepared
            response.headers["Content-Type"] = "application/json"
            response._content = json.dumps(payload).encode("utf-8")
            return response

        def answer(request: httpx.Request, content: bytes) -> httpx.Response:
            payload = self.respond(
                WireRequest(
                    method=request.method,
                    url=str(request.url),
                    authorized="Authorization" in request.headers,
                    body=_json_body(content),
                )
            )
            return httpx.Response(200, json=payload, request=request)

        def handle_sync(_transport: Any, request: httpx.Request) -> httpx.Response:
            return answer(request, request.read())

        async def handle(_transport: Any, request: httpx.Request) -> httpx.Response:
            return answer(request, await request.aread())

        with (
            patch.object(HTTPAdapter, "send", send),
            patch.object(httpx.HTTPTransport, "handle_request", handle_sync),
            patch.object(httpx.AsyncHTTPTransport, "handle_async_request", handle),
        ):
            yield self


def _json_body(raw: Any) -> Dict[str, Any]:
    if not raw:
        return {}
    body = json.loads(raw)
    return body if isinstance(body, dict) else {}


__all__ = [
    "HOSTS",
    "MockApis",
    "PAGE_SIZE",
    "Record",
    "UnmockedRequestError",
    "WireRequest",
    "parse_records",
    "to_adf",
    "to_storage",
    "to_wiki",
]
