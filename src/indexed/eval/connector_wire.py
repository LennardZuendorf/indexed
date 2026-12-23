"""Mocked Jira / Confluence / Outline / GitHub APIs, answered at the wire.

The connector suite has to measure what a user's index really contains, so
nothing inside a connector is stubbed: the readers build their own requests,
paginate and authenticate, and only the *transport* is replaced. ``requests``
(``atlassian.Jira`` included) funnels through ``HTTPAdapter.send`` and the
concurrent readers through ``httpx.AsyncHTTPTransport``, so two patches cover
every connector and a request nobody mocked raises instead of reaching the
network.

Records are authored once in Markdown (``eval/connectors/corpus/<source>.md``)
and rendered here into each API's own body format: ADF for Jira Cloud, wiki text
for Jira Server, storage XHTML for Confluence, Markdown for Outline and GitHub.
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
        return {
            "id": f"NODE_{number}",
            "number": int(number),
            "title": record.title,
            "body": record.body,
            "state": "OPEN",
            "url": url,
            "updatedAt": record.updated,
            "createdAt": record.updated,
            "author": {"login": "robin"},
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


_HANDLERS: Dict[str, Callable[[WireRequest, List[Record]], Optional[Dict]]] = {
    "jira": _jira_server,
    "jiraCloud": _jira_cloud,
    "confluence": _confluence_server,
    "confluenceCloud": _confluence_cloud,
    "outline": _outline,
    "github": _github,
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
    def installed(self) -> Generator["MockApis"]:
        """Serve ``requests`` and async ``httpx`` from this corpus while active."""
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

        async def handle(_transport: Any, request: httpx.Request) -> httpx.Response:
            payload = self.respond(
                WireRequest(
                    method=request.method,
                    url=str(request.url),
                    authorized="Authorization" in request.headers,
                    body=_json_body(await request.aread()),
                )
            )
            return httpx.Response(200, json=payload, request=request)

        with (
            patch.object(HTTPAdapter, "send", send),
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
