"""Notion API access for the connector, on the ``notion-client`` SDK."""

import asyncio
import base64
import html
import ipaddress
import logging
import mimetypes
import socket
import threading
from collections.abc import Set
from contextlib import closing
from datetime import datetime, timezone
from functools import partial
from pathlib import PurePosixPath
from typing import Any, Iterator, Optional
from urllib.parse import unquote, urlsplit

import httpx
from loguru import logger

from indexed.config import ConfigurationError
from indexed.parsing.router import DOCLING_EXTENSIONS
from indexed.utils.retry import execute_with_retry
from indexed.utils.strict_reads import fail_if_strict

from .notion_document_converter import child_ids, media_urls, replace_unknown
from .notion_state import (
    Inventory,
    NotionState,
    PageRecord,
    is_gone,
    take_inventory,
    title_of,
)
from .schema import normalize_id

_NOTION_VERSION = "2026-03-11"
_ATTEMPTS = 6
_BOT = "bot:"  # marks a workspace() answer that is no workspace id
_WINDOW = 100  # pages fetched before the first of them is yielded
_REDIRECTS = 5
_MAX_WAIT = 30  # seconds; a file host is whatever a page names
# No page is skipped for these, nor for a lost network: all would be skipped.
_ABORT = (401, 403, 429, 529)
# Manifest key -> reader attribute (and config field), written and replayed.
MANIFEST_OPTIONS = {
    "pageIds": "pages",
    "databaseIds": "databases",
    "excludeIds": "exclude",
    "databaseFilters": "database_filters",
    "includeAttachments": "include_attachments",
    "includeComments": "include_comments",
    "ocrEnabled": "ocr_enabled",
    "maxAttachmentSizeMb": "max_attachment_size_mb",
    "maxChunkTokens": "max_chunk_tokens",
    "batchSize": "batch_size",
    "maxConcurrentRequests": "max_concurrent_requests",
}


class NotionAPIError(Exception):
    """A Notion error response, in the shape ``utils.retry`` reads."""

    def __init__(
        self, status_code: int, code: str, response: Any, message: str = ""
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.response = response  # carries the Retry-After header
        super().__init__(f"Notion API error {status_code} ({code}): {message}")


class NotionDocumentReader:
    """Reads a Notion workspace. ``None`` from a getter means object_not_found."""

    def __init__(
        self,
        token: str,
        *,
        pages: Optional[list[str]] = None,
        databases: Optional[list[str]] = None,
        exclude: Optional[list[str]] = None,
        database_filters: Optional[dict[str, dict]] = None,
        include_attachments: bool = True,
        include_comments: bool = True,
        ocr_enabled: bool = True,
        max_attachment_size_mb: int = 10,
        max_chunk_tokens: int = 512,
        batch_size: int = 100,
        max_concurrent_requests: int = 3,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        from notion_client import Client

        self.pages = pages
        self.databases = databases
        self.exclude = exclude
        self.database_filters = database_filters
        self.include_attachments = include_attachments
        self.include_comments = include_comments
        self.ocr_enabled = ocr_enabled
        self.max_attachment_size_mb = max_attachment_size_mb
        self.max_chunk_tokens = max_chunk_tokens  # the converter's; kept to replay
        self.batch_size = batch_size
        self.max_concurrent_requests = max_concurrent_requests
        self._comments_forbidden = False
        self._comments_lock = threading.Lock()
        self._client = Client(
            client=httpx.Client(transport=transport),
            auth=token,
            notion_version=_NOTION_VERSION,
            retry=False,  # utils.retry is the only retry policy
            log_level=logging.ERROR,  # failures are reported by us
        )
        # Its own client: a file URL must never see the Notion token.
        # No keepalive: a connection is keyed by IP but verified for one name.
        self._files = httpx.Client(
            transport=transport,
            timeout=60,
            limits=httpx.Limits(max_keepalive_connections=0),
        )
        self.known: Optional[NotionState] = None
        self.inventory: Optional[Inventory] = None
        self.synced_at = ""
        self.workspace_id = ""
        self.kept: set[str] = set()  # deletion candidates that were not gone
        self.fetched: dict[str, PageRecord] = {}
        self.failed: set[str] = set()

    def workspace(self) -> str:
        """Return the workspace id of the token, else ``bot:<bot id>``."""
        me = self._request("GET", "users/me")
        return me.get("bot", {}).get("workspace_id") or f"{_BOT}{me['id']}"

    def take_inventory(
        self, known: Optional[NotionState], indexed: Set[str] = frozenset()
    ) -> Inventory:
        """Return the selected pages that exist now; see ``notion_state``."""
        return take_inventory(self, known, indexed)

    def scan(
        self, known: Optional[NotionState], indexed: Set[str] = frozenset()
    ) -> Inventory:
        """Take the inventory and note when and where, for the next state."""
        self.known = known
        self.synced_at = datetime.now(timezone.utc).isoformat()
        self.workspace_id = self.workspace()
        if known and not known.workspace.startswith(_BOT):
            if self.workspace_id.startswith(_BOT):
                self.workspace_id = known.workspace  # keep what can be compared
            elif self.workspace_id != known.workspace:
                raise ConfigurationError(
                    "NOTION_TOKEN belongs to another workspace than this collection; "
                    "use its token, or create the collection again"
                )
        self.inventory = self.take_inventory(known, indexed)
        return self.inventory

    def read_all_documents(self) -> Iterator[dict]:
        """Yield the converter's input for each selected page."""
        yield from self.read(self._ids())

    def read(self, ids: list[str]) -> Iterator[dict]:
        """Yield the converter's input for each of ``ids`` still there."""
        for start in range(0, len(ids), _WINDOW):
            yield from asyncio.run(self._fetch_window(ids[start : start + _WINDOW]))
        if self.failed:
            logger.warning(
                "{} Notion page(s) failed and will be retried by the next update",
                len(self.failed),
            )

    def get_number_of_documents(self) -> int:
        return len(self._ids())

    def get_reader_details(self) -> dict:
        options = {key: getattr(self, name) for key, name in MANIFEST_OPTIONS.items()}
        return {"type": "notion", **options}

    def _ids(self) -> list[str]:
        inventory = self.inventory or self.scan(None)
        return list(inventory.pages)

    async def _fetch_window(self, ids: list[str]) -> list[dict]:
        semaphore = asyncio.Semaphore(self.max_concurrent_requests)

        async def fetch(id: str) -> Optional[dict]:
            async with semaphore:
                return await asyncio.to_thread(self._fetch_or_skip, id)

        return [doc for doc in await asyncio.gather(*map(fetch, ids)) if doc]

    def _fetch_or_skip(self, id: str) -> Optional[dict]:
        assert self.inventory is not None
        try:
            return self._fetch(id, self.inventory)
        except Exception as error:
            lost = isinstance(error, (ConnectionError, TimeoutError))
            status = getattr(error, "status_code", None)
            if lost or status in _ABORT:
                raise
            # Gone since the listing: nothing failed.
            if (isinstance(error, LookupError) or status == 404) and is_gone(
                self.page(id)
            ):
                return None
            fail_if_strict(f"Failed to fetch Notion page {id}", error)
            self.failed.add(id)
            logger.warning(
                "Failed to fetch Notion page '{}' ({}): {}",
                self.inventory.titles.get(id, ""),
                id,
                error,
            )
            return None

    def _fetch(self, id: str, inventory: Inventory) -> dict:
        page = inventory.pages[id]
        response = self.markdown(id)
        if response is None:
            raise LookupError("its content is no longer readable")
        markdown, whole = self._full_markdown(id, response)
        relations = self._relations(id, page, inventory)
        above: list[str] = []
        parent = inventory.parents.get(id)
        while parent and parent not in above:
            above.append(parent)
            parent = inventory.parents.get(parent)
        shown = {other: inventory.titles.get(other, "") for other in above}
        shown.update(pair for pairs in relations.values() for pair in pairs)
        attachments, complete = [], True
        if self.include_attachments:
            attachments, complete = self._attachments(markdown)
        doc = {
            "page": {**page, "id": id},  # the id the index knows
            "markdown": markdown,
            "relations": relations,
            "parent_path": [shown[other] or "Untitled" for other in reversed(above)],
            "parent_id": inventory.parents.get(id),
            "comments": self.comments(id) if self.include_comments else [],
            "attachments": attachments,
        }
        self.fetched[id] = PageRecord(
            id,
            # No edit stamp matches "": a partial read is tried again.
            page["last_edited_time"] if complete and whole else "",
            inventory.parents.get(id),
            child_ids(markdown),
            shown,
            inventory.ancestors[id],
        )
        return doc

    def _relations(
        self, page_id: str, page: dict, inventory: Inventory
    ) -> dict[str, list[tuple[str, str]]]:
        """Return ``(id, title)`` of every target of each relation property."""
        relations = {}
        for name, prop in page.get("properties", {}).items():
            if prop.get("type") != "relation":
                continue
            if prop.get("has_more"):
                targets = self.relation_ids(page_id, prop["id"])
            else:
                targets = [item["id"] for item in prop["relation"]]
            pairs = []
            for target in map(normalize_id, targets):
                if target not in inventory.titles:
                    found = self.lookup(target, "page", "database", "data_source")
                    inventory.titles[target] = title_of(found) if found else ""
                pairs.append((target, inventory.titles[target]))
            relations[name] = pairs
        return relations

    def _full_markdown(self, page_id: str, response: dict) -> tuple[str, bool]:
        """Put cut-off subtrees and link preview URLs where their tags stand.

        The second value is ``False`` if content was cut off with nothing to ask for.
        """
        whole = True

        def cut_short(part: dict) -> list[str]:
            ids = part.get("unknown_block_ids") or []
            nonlocal whole
            if part.get("truncated") and not ids:
                whole = False
                _warn_incomplete(page_id)
            return ids

        pending = list(cut_short(response))
        subtrees: dict[str, str] = {}
        seen: set[str] = set()
        while pending:
            id = normalize_id(pending.pop(0))
            if id in seen:
                continue
            seen.add(id)
            try:
                part = self.markdown(id)
            except NotionAPIError as error:
                if error.code != "validation_error":  # a block with no Markdown
                    raise
                _warn_incomplete(page_id)  # lasting, so still complete
                continue
            if part:  # else not shared with the integration
                subtrees[id] = part.get("markdown") or ""
                pending += cut_short(part)

        def expand(url: str) -> Optional[str]:
            try:
                id = normalize_id(url.rsplit("#", 1)[-1])
            except ValueError:
                return None
            if id in subtrees:
                return replace_unknown(subtrees.pop(id), expand)
            block = self.block(id) or {}
            target = block.get(block.get("type", ""), {}).get("url")
            return f'<link-preview url="{html.escape(target)}"/>' if target else None

        text = replace_unknown(response.get("markdown") or "", expand)
        while subtrees:  # no tag named them
            rest = subtrees.pop(next(iter(subtrees)))
            text += "\n\n" + replace_unknown(rest, expand)
        return text, whole

    def _attachments(self, markdown: str) -> tuple[list[dict], bool]:
        """Return the files and whether none is missing for a passing reason."""
        found, complete = [], True
        for url, tag in media_urls(markdown).items():
            if not url.lower().startswith(("http://", "https://")):
                continue
            # Never log the URL itself: its query signs it.
            name = "attachment"
            try:
                name = unquote(urlsplit(url).path).rsplit("/", 1)[-1] or name
                attachment = execute_with_retry(
                    partial(self._download, url, name, tag),
                    f"attachment {name}",
                    max_delay=_MAX_WAIT,
                )
            except Exception as error:
                complete = complete and not _may_work_later(error, url)
                reason = (
                    str(error) if isinstance(error, _Refused) else type(error).__name__
                )
                logger.warning("Skipping Notion attachment {}: {}", name, reason)
                continue
            if attachment:
                found.append(attachment)
        return found, complete

    def _download(self, url: str, name: str, tag: str = "file") -> Optional[dict]:
        """Return a file as the converter takes it; raised errors hold no URL."""
        limit = self.max_attachment_size_mb * 1024 * 1024
        data = bytearray()
        target = httpx.URL(url)
        try:
            for _ in range(_REDIRECTS + 1):
                with closing(self._open(target)) as response:
                    if response.has_redirect_location:
                        target = target.join(response.headers["location"])
                        continue
                    if not response.is_success:
                        raise NotionAPIError(
                            response.status_code, "attachment", response
                        )
                    kind = response.headers.get("content-type", "").split(";")[0]
                    # A sign-in or player page, not the file.
                    if tag != "file" and kind.strip().lower() == "text/html":
                        logger.debug("Skipping HTML Notion attachment {}", name)
                        return None
                    size = int(response.headers.get("content-length") or 0)
                    for piece in response.iter_bytes() if size <= limit else ():
                        data += piece
                        if len(data) > limit:
                            break
                break
            else:
                raise _Refused("too many redirects")
        except httpx.TransportError as error:
            raise ConnectionError(type(error).__name__) from None
        if max(size, len(data)) > limit:
            raise _Refused(f"over {self.max_attachment_size_mb} MB")
        if not PurePosixPath(name).suffix:
            name += mimetypes.guess_extension(kind) or ""
        # Audio, video and archives would be indexed as noise.
        if (
            b"\0" in data
            and PurePosixPath(name).suffix.lower() not in DOCLING_EXTENSIONS
        ):
            logger.debug("Skipping binary Notion attachment {}", name)
            return None
        return {"filename": name, "bytes": base64.b64encode(data).decode("ascii")}

    def _open(self, url: httpx.URL) -> httpx.Response:
        """GET ``url`` from an address that was checked, not from a new lookup."""
        addresses = _public_addresses(url)
        # A proxy resolves the name itself, so there is no address to pin.
        if self._files._transport_for_url(url) is not self._files._transport:
            return self._files.send(self._files.build_request("GET", url), stream=True)
        host = url.netloc.decode("ascii")
        name = url.raw_host.decode("ascii")  # SNI, and what TLS verifies
        for number, address in enumerate(addresses, 1):
            request = self._files.build_request(
                "GET",
                url.copy_with(host=address),
                headers={"Host": host},
                extensions={"sni_hostname": name},
            )
            try:
                return self._files.send(request, stream=True)
            except httpx.ConnectError, httpx.ConnectTimeout:
                if number == len(addresses):
                    raise
        raise _UnknownHost("unknown host")

    def search_objects(self) -> list[dict]:
        """Return every page and data source that search lists."""
        found: list[dict] = []
        for response in self._paginate("POST", "search"):
            found.extend(response["results"])
            if _is_incomplete(response):
                # Not fatal: every indexed page is asked for by id anyway.
                logger.warning("Notion search hit its result limit; results are cut")
        return found

    def data_source_rows(
        self, id: str, filter: Optional[dict]
    ) -> Optional[tuple[list[dict], bool]]:
        """Return the rows matching ``filter`` and whether that is all of them."""
        params = {"filter": filter} if filter else {}
        rows: list[dict] = []
        complete = True
        try:
            for response in self._paginate("POST", f"data_sources/{id}/query", params):
                rows.extend(response["results"])
                complete = complete and not _is_incomplete(response)
        except NotionAPIError as error:
            if error.code == "object_not_found":
                return None
            if not filter or error.code != "validation_error":
                raise
            parent = (self.data_source(id) or {}).get("parent", {})
            raise NotionAPIError(
                error.status_code,
                error.code,
                error.response,
                f"rejected the filter for database {parent.get('database_id')} "
                f"(data source {id}): {error.response}",
            ) from error
        if not complete:
            message = (
                f"Notion data source {id} hit the query result limit; rows are "
                "missing. Narrow it with database_filters, then create the collection "
                "again"
            )
            fail_if_strict(message)
            logger.warning(message)
        return rows, complete

    def page(self, id: str) -> Optional[dict]:
        return self._find(f"pages/{id}")

    def database(self, id: str) -> Optional[dict]:
        return self._find(f"databases/{id}")

    def data_source(self, id: str) -> Optional[dict]:
        return self._find(f"data_sources/{id}")

    def block(self, id: str) -> Optional[dict]:
        return self._find(f"blocks/{id}")

    def lookup(self, id: str, *kinds: str) -> Optional[dict]:
        """Return the first of ``kinds`` (getter names) that ``id`` names."""
        for kind in kinds:
            try:
                if found := getattr(self, kind)(id):
                    return found
            except NotionAPIError as error:
                # Notion may answer this for an id of another kind.
                if len(kinds) == 1 or error.code != "validation_error":
                    raise
        return None

    def markdown(self, id: str) -> Optional[dict]:
        # Not ``pages.retrieve_markdown``: it drops ``markdown_version``.
        return self._find(f"pages/{id}/markdown", {"markdown_version": "v2"})

    def relation_ids(self, page_id: str, property_id: str) -> list[str]:
        """Return all targets of a relation property, past the 25 a page shows."""
        path = f"pages/{page_id}/properties/{property_id}"
        return [
            item["relation"]["id"]
            for response in self._paginate("GET", path)
            for item in response["results"]
        ]

    def comments(self, page_id: str) -> list[dict]:
        """Return page-level comments; none without the read-comments capability."""
        if self._comments_forbidden:
            return []
        try:
            return [
                comment
                for response in self._paginate("GET", "comments", {"block_id": page_id})
                for comment in response["results"]
            ]
        except NotionAPIError as error:
            if error.status_code != 403:
                raise
            with self._comments_lock:
                if not self._comments_forbidden:
                    self._comments_forbidden = True
                    logger.warning(
                        "Notion integration cannot read comments; indexing without them"
                    )
            return []

    def _find(self, path: str, query: Optional[dict] = None) -> Optional[dict]:
        try:
            return self._request("GET", path, query=query)
        except NotionAPIError as error:
            if error.code == "object_not_found":
                return None
            raise

    def _paginate(
        self, method: str, path: str, params: Optional[dict] = None
    ) -> Iterator[dict]:
        """Yield each response page; cursors go in the body of a POST."""
        params = {**(params or {}), "page_size": self.batch_size}
        while True:
            where = {"body" if method == "POST" else "query": params}
            response = self._request(method, path, **where)
            yield response
            if not response.get("has_more"):
                return
            params = {**params, "start_cursor": response["next_cursor"]}

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Optional[dict] = None,
        body: Optional[dict] = None,
    ) -> dict:
        from notion_client.errors import HTTPResponseError, RequestTimeoutError

        def send() -> dict:
            try:
                return self._client.request(
                    path=path, method=method, query=query, body=body
                )
            except HTTPResponseError as error:
                code = getattr(error.code, "value", error.code)
                raise NotionAPIError(error.status, code, error, str(error)) from error
            except RequestTimeoutError:
                raise TimeoutError(f"Notion request timed out: {path}") from None
            except httpx.RequestError as error:
                # The type only: a transport message can quote the auth header.
                raise ConnectionError(
                    f"Notion request failed: {type(error).__name__} on {path}"
                ) from None

        return execute_with_retry(send, f"{method} {path}", retries=_ATTEMPTS)


class _Refused(Exception):
    """An attachment we will not take, now or on a later run."""


class _UnknownHost(_Refused):
    """A name that did not resolve."""


def _notion_hosted(url: str) -> bool:
    """Is ``url`` a file Notion stores, rather than a link to somewhere else."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return False
    if host.endswith(".amazonaws.com"):
        buckets = ("prod-files-secure.", "secure.notion-static.com.")
        return host.startswith(buckets) or parts.path.startswith(
            "/secure.notion-static.com/"
        )
    domains = ("notion.so", "notion-static.com", "notionusercontent.com")
    return any(host == d or host.endswith(f".{d}") for d in domains)


def _may_work_later(error: Exception, url: str) -> bool:
    """Whether a failed download leaves the page to be read again.

    Only for a file Notion hosts: a dead external link must not hold its page back
    for ever. Then as ``strict_reads.fail_if_transient``, and Notion's file host
    does exist, so an unknown host passes too.
    """
    if not _notion_hosted(url):
        return False
    if isinstance(error, _UnknownHost):
        return True
    if isinstance(error, (_Refused, httpx.InvalidURL, ValueError)):
        return False
    status = getattr(error, "status_code", None)
    return status is None or status >= 500 or status in (401, 408, 429)


def _public_addresses(url: httpx.URL) -> list[str]:
    """Resolve ``url``; refuse it if it could reach this machine or its network."""
    if url.scheme not in ("http", "https") or not url.host:
        raise _Refused("not an http(s) URL")
    try:
        host = url.raw_host.decode("ascii")
        found = socket.getaddrinfo(host, url.port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        if error.errno == socket.EAI_AGAIN:
            raise ConnectionError("name resolution failed") from None
        raise _UnknownHost("unknown host") from None
    addresses = [str(address[0]).split("%")[0] for *_, address in found]
    for ip in map(ipaddress.ip_address, addresses):
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise _Refused("not a public address")
    return addresses


def _warn_incomplete(page_id: str) -> None:
    logger.warning("Notion page {} is incomplete: content was cut off", page_id)


def _is_incomplete(response: dict) -> bool:
    return response.get("request_status", {}).get("type") == "incomplete"


__all__ = ["MANIFEST_OPTIONS", "NotionAPIError", "NotionDocumentReader"]
