"""Notion API access for the connector, on the ``notion-client`` SDK."""

import logging
import threading
from typing import Any, Iterator, Optional

import httpx
from loguru import logger

from indexed.utils.retry import execute_with_retry

from .notion_state import Inventory, NotionState, take_inventory

_NOTION_VERSION = "2026-03-11"
_ATTEMPTS = 6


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

    def workspace(self) -> str:
        """Return the workspace id of the token, else the bot's own id."""
        me = self._request("GET", "users/me")
        return me.get("bot", {}).get("workspace_id") or me["id"]

    def take_inventory(self, known: Optional[NotionState]) -> Inventory:
        """Return the selected pages that exist now; see ``notion_state``."""
        return take_inventory(self, known)

    def search_objects(self) -> list[dict]:
        """Return every page and data source that search lists."""
        found: list[dict] = []
        for response in self._paginate("POST", "search"):
            found.extend(response["results"])
            if _is_incomplete(response):
                logger.warning("Notion search hit its result limit; results are cut")
        return found

    def data_source_rows(
        self, id: str, filter: Optional[dict]
    ) -> tuple[list[dict], bool]:
        """Return the rows matching ``filter`` and whether that is all of them."""
        params = {"filter": filter} if filter else {}
        rows: list[dict] = []
        complete = True
        try:
            for response in self._paginate("POST", f"data_sources/{id}/query", params):
                rows.extend(response["results"])
                complete = complete and not _is_incomplete(response)
        except NotionAPIError as error:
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
            logger.warning(
                "Notion data source {} hit the query result limit; rows are missing", id
            )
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


def _is_incomplete(response: dict) -> bool:
    return response.get("request_status", {}).get("type") == "incomplete"


__all__ = ["NotionAPIError", "NotionDocumentReader"]
