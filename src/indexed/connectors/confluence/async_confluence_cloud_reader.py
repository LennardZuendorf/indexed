"""Confluence Cloud document reader.

Atlassian deprecated the v1 content reads under RFC-19 and sites answer them with
410; CQL search, ``user/current`` and the attachment download are not deprecated.
So pages and comments come from CQL search (v2 ``inline-comments`` answers 404 for
many commented pages), attachment listings from v2. The class keeps its name;
reads are sequential.
"""

import re
import urllib.parse
from typing import Any

from loguru import logger

from indexed.utils.batch import read_items_in_batches
from indexed.utils.strict_reads import (
    fail_if_strict,
    fail_if_transient,
)
from indexed.utils.retry import execute_with_retry

from ._pagination import follow_next, resolve_link


class ConfluenceCloudAPIError(Exception):
    """Custom exception for Confluence Cloud API errors with detailed information."""

    def __init__(self, status_code: int, reason: str, message: str, url: str):
        """
        Initialize ConfluenceCloudAPIError with HTTP details for a failed Confluence Cloud API request.

        Parameters:
            status_code (int): HTTP status code returned by the API.
            reason (str): HTTP reason phrase or short description of the error.
            message (str): Detailed error message extracted from the response body or fallback text.
            url (str): The request URL that produced the error.
        """
        self.status_code = status_code
        self.reason = reason
        self.message = message
        self.url = url
        self.response = None
        super().__init__(self._format_message())

    def _format_message(self) -> str:
        """
        Format a multi-line string that describes this Confluence Cloud API error.

        Returns:
            str: A human-readable message containing the HTTP status code and reason, the request URL, and the API error message.
        """
        return (
            f"Confluence Cloud API Error ({self.status_code} {self.reason})\n"
            f"  URL: {self.url}\n"
            f"  Message: {self.message}"
        )


# The most a v2 listing returns, and a search that expands bodies.
_V2_LIMIT = 250
_SEARCH_LIMIT = 50


class AsyncConfluenceCloudDocumentReader:
    """Confluence Cloud reader."""

    is_cloud = True

    def __init__(
        self,
        base_url: str,
        query: str,
        email: str,
        api_token: str,
        batch_size: int = 50,
        number_of_retries: int = 3,
        retry_delay: int = 1,
        max_skipped_items_in_row: int = 5,
        read_all_comments: bool = False,
        include_attachments: bool = False,
        max_attachment_size_mb: int = 10,
    ):
        if not email or not api_token:
            raise ValueError(
                "Both 'email' and 'api_token' must be provided for Confluence Cloud."
            )

        from .._url_guard import is_cloud_host

        if not is_cloud_host(base_url):
            raise ValueError(
                "Base URL must be a Confluence Cloud URL (ending with .atlassian.net)"
            )

        # Every request path below starts with /wiki already.
        self.base_url = base_url.rstrip("/").removesuffix("/wiki")
        self.query = self.build_page_query(query)
        self.email = email
        self.api_token = api_token
        self.batch_size = batch_size
        self.expand = (
            "content.body.storage,content.ancestors,content.version,content.children.comment"
            if read_all_comments
            else "content.body.storage,content.ancestors,content.version,content.children.comment.body.storage"
        )
        self.number_of_retries = number_of_retries
        self.retry_delay = retry_delay
        self.max_skipped_items_in_row = max_skipped_items_in_row
        self.read_all_comments = read_all_comments
        self.include_attachments = include_attachments
        self.max_attachment_size_bytes = max_attachment_size_mb * 1024 * 1024

    def read_all_documents(self):
        """Read all documents, one page at a time."""
        for page in self._read_pages_sync():
            content = page["content"]
            kind = content.get("type", "page")
            doc: dict = {
                "page": page,
                "comments": self._or_empty(
                    "comments",
                    content["id"],
                    lambda: self.read_comments(content["id"], kind),
                ),
            }
            if self.include_attachments:
                listed = self._or_empty(
                    "attachments",
                    content["id"],
                    lambda: self.list_attachments(content["id"], kind),
                )
                doc["attachments"] = [
                    a for a in map(self.download_attachment, listed) if a
                ]
            yield doc

    @staticmethod
    def _or_empty(what: str, page_id: str, read) -> list:
        try:
            return read()
        except Exception as e:
            fail_if_strict(f"Confluence: could not read {what} of page {page_id}", e)
            logger.warning(f"Failed to fetch {what} for page {page_id}: {e}")
            return []

    def get_number_of_documents(self) -> int:
        import requests

        response = requests.get(
            url=f"{self.base_url}/wiki/rest/api/search",
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            params={"cql": self.query, "limit": 1, "start": 0},
            auth=(self.email, self.api_token),
        )
        response.raise_for_status()
        return response.json()["totalSize"]

    def get_reader_details(self) -> dict:
        return {
            "type": "confluenceCloud",
            "baseUrl": self.base_url,
            "query": self.query,
            "expand": self.expand,
            "batchSize": self.batch_size,
            "readAllComments": self.read_all_comments,
            "includeAttachments": self.include_attachments,
        }

    @staticmethod
    def build_page_query(user_query):
        """
        Ensure a Confluence CQL query targets pages by adding a `type=page` clause when necessary.

        Parameters:
            user_query (str): The user-supplied CQL fragment. May be empty or already include a `type=page` clause.

        Returns:
            str: The original `user_query` if it already contains a `type=page` clause, otherwise a query prefixed with `type=page AND (...)`. If `user_query` is empty, returns `"type=page"`.
        """
        if not user_query:
            return "type=page"

        # Check if user query already contains type=page (with various spacing)
        if re.search(r"\btype\s*=\s*page\b", user_query, re.IGNORECASE):
            return user_query

        return f"type=page AND ({user_query})"

    @staticmethod
    def parse_url_params(url):
        parsed = urllib.parse.urlparse(url)
        query_params = urllib.parse.parse_qs(parsed.query)
        return (
            {key: values for key, values in query_params.items()}
            if query_params
            else {}
        )

    def _read_pages_sync(self):
        """Read pages using sync requests (pagination is sequential by nature).

        Wired through ``read_items_in_batches`` (mirroring
        ``ConfluenceDocumentReader.__read_items``) so that
        ``max_skipped_items_in_row`` is honored: a page that keeps failing
        is skipped-and-logged rather than aborting the whole read. The page
        fetch is wrapped in ``execute_with_retry`` for parity with the sync
        sibling — previously this was a raw, unretried ``requests.get`` call.
        """
        import requests

        def read_batch_func(
            start_at: int, batch_size: int, cursor: str | None
        ) -> dict[str, Any]:
            params: dict[str, Any] = {
                "cql": self.query,
                "limit": batch_size,
                "start": start_at,
                "expand": self.expand,
            }
            if cursor:
                params["cursor"] = cursor

            def do_request() -> dict[str, Any]:
                response = requests.get(
                    url=f"{self.base_url}/wiki/rest/api/search",
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                    },
                    params=params,
                    auth=(self.email, self.api_token),
                )
                try:
                    response.raise_for_status()
                except Exception:
                    error_message = "Unknown error"
                    try:
                        error_body = response.json()
                        error_message = error_body.get("message", error_message)
                    except Exception:
                        error_message = (
                            response.text[:500] if response.text else error_message
                        )
                    raise ConfluenceCloudAPIError(
                        status_code=response.status_code,
                        reason=response.reason,
                        message=error_message,
                        url=response.url,
                    )
                return response.json()

            return execute_with_retry(
                do_request,
                f"GET {self.base_url}/wiki/rest/api/search (start={start_at})",
                self.number_of_retries,
                self.retry_delay,
            )

        def parse_cursor(result: dict[str, Any]) -> str | None:
            return self.parse_url_params(result.get("_links", {}).get("next", "")).get(
                "cursor", [None]
            )[0]

        return read_items_in_batches(
            read_batch_func,
            fetch_items_from_result_func=lambda result: result.get("results", []),
            fetch_total_from_result_func=lambda result: result.get("totalSize", 0),
            batch_size=self.batch_size,
            max_skipped_items_in_row=self.max_skipped_items_in_row,
            itemsName="pages",
            source=f"Confluence query {self.query!r}",
            cursor_parser=parse_cursor,
        )

    # --- shared with partial sync (``sync.py``) ---------------------------------

    @property
    def api_root(self) -> str:
        return f"{self.base_url}/wiki"

    def get_json(self, url: str, params: dict[str, Any] | None) -> dict[str, Any]:
        import requests

        def do_request() -> dict[str, Any]:
            response = requests.get(
                url=url,
                headers={"Accept": "application/json"},
                params=params,
                auth=(self.email, self.api_token),
                timeout=60,
            )
            try:
                response.raise_for_status()
            except requests.HTTPError:
                error = ConfluenceCloudAPIError(
                    status_code=response.status_code,
                    reason=response.reason,
                    message=response.text[:500],
                    url=response.url,
                )
                error.response = response  # Retry-After
                raise error from None
            return response.json()

        return execute_with_retry(
            do_request, f"GET {url}", self.number_of_retries, self.retry_delay
        )

    def read_comments(
        self, page_id: str, kind: str = "page", *, bodies: bool = True
    ) -> list:
        """A page's comments, inline ones too; replies with ``read_all_comments``."""
        params = {
            "cql": f"type=comment and container={page_id}",
            "expand": "version,ancestors,body.storage"
            if bodies
            else "version,ancestors",
            "limit": _SEARCH_LIMIT,
        }
        url = f"{self.api_root}/rest/api/content/search"
        comments = [
            comment
            for comment in follow_next(self.get_json, url, params, self.api_root)
            if comment.get("status", "current") == "current"
            and (
                self.read_all_comments
                or all(a.get("type") != "comment" for a in comment["ancestors"])
            )
        ]
        # Numeric ids in the order they were written.
        return sorted(comments, key=lambda c: (len(str(c["id"])), str(c["id"])))

    def list_attachments(self, page_id: str, kind: str = "page") -> list:
        url = f"{self.api_root}/api/v2/{kind}s/{page_id}/attachments"
        return [
            {
                "id": att["id"],
                "title": att.get("title", "unknown"),
                "version": (att.get("version") or {}).get("number"),
                "size": att.get("fileSize", 0),
                "mediaType": att.get("mediaType", ""),
                # v2 ``downloadLink`` answers 401 to an API token.
                "download": f"/rest/api/content/{page_id}/child/attachment/"
                f"{att['id']}/download",
            }
            for att in follow_next(
                self.get_json, url, {"limit": _V2_LIMIT}, self.api_root
            )
        ]

    def download_attachment(self, attachment: dict) -> dict | None:
        """The attachment with its bytes; ``None`` if it is skipped."""
        import requests

        size = attachment["size"]
        if size > self.max_attachment_size_bytes:
            logger.warning(
                f"Skipping attachment {attachment['title']} "
                f"({size / 1024 / 1024:.1f} MB) — exceeds limit"
            )
            return None
        if not attachment["download"]:
            return None
        failure = f"Confluence: could not download attachment {attachment['title']}"
        try:
            # Cloud redirects to its media CDN, so the origin guard does not
            # apply (connectors-credential-security.md); requests drops the
            # credentials on the way.
            response = requests.get(
                url=resolve_link(attachment["download"], self.api_root),
                auth=(self.email, self.api_token),
                timeout=60,
            )
        except Exception as e:
            fail_if_transient(failure, cause=e)
            logger.warning(f"{failure}: {type(e).__name__}")
            return None
        if not response.ok:
            fail_if_transient(failure, status=response.status_code)
            logger.warning(f"{failure}: HTTP {response.status_code}")
            return None
        return {
            "filename": attachment["title"],
            "bytes": response.content,
            "mimeType": attachment["mediaType"],
        }
