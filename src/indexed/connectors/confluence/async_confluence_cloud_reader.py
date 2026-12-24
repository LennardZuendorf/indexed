"""Async Confluence Cloud document reader using httpx for concurrent requests.

Parallelizes page comment fetching to speed up indexing of Confluence Cloud
instances with many pages containing comments.
"""

import asyncio
import re
import urllib.parse
from typing import Any

import httpx
from loguru import logger

from indexed.utils.batch import read_items_in_batches
from indexed.utils.retry import execute_with_retry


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


# Window size for concurrent comment fetching to limit memory usage
_COMMENT_FETCH_WINDOW = 100


class AsyncConfluenceCloudDocumentReader:
    """Confluence Cloud reader that uses async HTTP for concurrent comment fetching.

    The page listing is done sequentially (Confluence API requires cursor-based
    pagination), but comment fetching for multiple pages is done concurrently
    in windows to limit memory usage.
    """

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
        max_concurrent_requests: int = 10,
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
        self.max_concurrent_requests = max_concurrent_requests
        self.include_attachments = include_attachments
        self.max_attachment_size_bytes = max_attachment_size_mb * 1024 * 1024

    def read_all_documents(self):
        """Read all documents, fetching comments concurrently in windows."""
        window = []
        for page in self._read_pages_sync():
            window.append(page)
            if len(window) >= _COMMENT_FETCH_WINDOW:
                yield from self._yield_pages_with_comments(window)
                window = []
        if window:
            yield from self._yield_pages_with_comments(window)

    def _yield_pages_with_comments(self, pages: list):
        """Fetch comments (and optionally attachments) for a window of pages."""
        comments_map = asyncio.run(self._fetch_all_comments_async(pages))
        attachments_map: dict = {}
        if self.include_attachments:
            attachments_map = asyncio.run(self._fetch_all_attachments_async(pages))
        for i, page in enumerate(pages):
            doc: dict = {"page": page, "comments": comments_map.get(i, [])}
            if self.include_attachments:
                doc["attachments"] = attachments_map.get(i, [])
            yield doc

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
            cursor_parser=parse_cursor,
        )

    async def _fetch_all_comments_async(self, pages: list) -> dict:
        """Fetch comments for all pages concurrently using httpx."""
        semaphore = asyncio.Semaphore(self.max_concurrent_requests)
        comments_map: dict = {}

        async with httpx.AsyncClient(
            auth=(self.email, self.api_token),
            timeout=30.0,
            limits=httpx.Limits(
                max_connections=self.max_concurrent_requests,
                max_keepalive_connections=5,
            ),
        ) as client:
            tasks = [
                self._fetch_comments_for_page(client, semaphore, page) for page in pages
            ]

            results = await asyncio.gather(*tasks, return_exceptions=True)

            for i, result in enumerate(results):
                # BaseException, not Exception: return_exceptions=True can also
                # surface asyncio.CancelledError, which is a BaseException and
                # must not fall through to the success branch below.
                if isinstance(result, BaseException):
                    logger.warning(f"Failed to fetch comments for page {i}: {result}")
                    comments_map[i] = []
                else:
                    comments_map[i] = result

        return comments_map

    async def _fetch_comments_for_page(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        page: dict,
    ) -> list:
        """Fetch comments for a single page."""
        comment_size = (
            page.get("content", {})
            .get("children", {})
            .get("comment", {})
            .get("size", 0)
        )
        if comment_size == 0:
            return []

        if not self.read_all_comments:
            return (
                page.get("content", {})
                .get("children", {})
                .get("comment", {})
                .get("results", [])
            )

        content_id = page["content"]["id"]
        all_comments = []
        start = 0

        while True:
            async with semaphore:
                for attempt in range(self.number_of_retries):
                    try:
                        response = await client.get(
                            f"{self.base_url}/wiki/rest/api/content/{content_id}/child/comment",
                            params={
                                "limit": self.batch_size,
                                "start": start,
                                "expand": "body.storage",
                                "depth": "all",
                            },
                            headers={
                                "Accept": "application/json",
                                "Content-Type": "application/json",
                            },
                        )
                        response.raise_for_status()
                        break
                    except Exception as e:
                        if attempt == self.number_of_retries - 1:
                            raise
                        logger.debug(
                            f"Retry {attempt + 1} for comments of page {content_id}: {e}"
                        )
                        await asyncio.sleep(self.retry_delay * (attempt + 1))

            result = response.json()
            comments = result.get("results", [])
            total = result.get("size", 0)

            all_comments.extend(comments)
            start += len(comments)
            if start >= total:
                break

        return all_comments

    async def _fetch_all_attachments_async(self, pages: list) -> dict:
        """Fetch attachments for all pages concurrently."""
        semaphore = asyncio.Semaphore(self.max_concurrent_requests)
        attachments_map: dict = {}

        # Atlassian Cloud serves attachment bytes via a 302 redirect to a
        # media/S3 CDN — follow_redirects=True is required or every
        # attachment download fails on the redirect (D1). The CDN is a
        # legitimate off-origin host, so _url_guard is deliberately not
        # applied to this client (see docs/spec/tech/connectors/connectors-credential-security.md).
        async with httpx.AsyncClient(
            auth=(self.email, self.api_token),
            timeout=60.0,
            follow_redirects=True,
            limits=httpx.Limits(
                max_connections=self.max_concurrent_requests,
                max_keepalive_connections=5,
            ),
        ) as client:
            tasks = [
                self._fetch_attachments_for_page(client, semaphore, page)
                for page in pages
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for i, result in enumerate(results):
                # BaseException, not Exception: return_exceptions=True can also
                # surface asyncio.CancelledError, which is a BaseException and
                # must not fall through to the success branch below.
                if isinstance(result, BaseException):
                    logger.warning(
                        f"Failed to fetch attachments for page {i}: {result}"
                    )
                    attachments_map[i] = []
                else:
                    attachments_map[i] = result

        return attachments_map

    async def _fetch_attachments_for_page(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        page: dict,
    ) -> list[dict]:
        """Fetch and download attachments for a single page."""
        content_id = page.get("content", {}).get("id", "")
        if not content_id:
            return []

        # List attachments
        async with semaphore:
            try:
                response = await client.get(
                    f"{self.base_url}/wiki/rest/api/content/{content_id}/child/attachment",
                    params={"limit": 100},
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
            except Exception as e:
                logger.warning(f"Failed to list attachments for page {content_id}: {e}")
                return []

        att_results = response.json().get("results", [])
        downloaded: list[dict] = []

        for att in att_results:
            size = att.get("extensions", {}).get("fileSize", 0)
            if size > self.max_attachment_size_bytes:
                logger.warning(
                    f"Skipping attachment {att.get('title')} "
                    f"({size / 1024 / 1024:.1f} MB) — exceeds limit"
                )
                continue

            download_link = att.get("_links", {}).get("download", "")
            if not download_link:
                continue

            download_url = f"{self.base_url}/wiki{download_link}"
            async with semaphore:
                try:
                    resp = await client.get(download_url)
                    # The 302 to the CDN is already followed by the client
                    # above; only a real (4xx/5xx) failure should skip the
                    # attachment here (D1).
                    if not resp.is_success:
                        logger.warning(
                            f"Failed to download attachment: HTTP {resp.status_code}"
                        )
                        continue
                    downloaded.append(
                        {
                            "filename": att.get("title", "unknown"),
                            "bytes": resp.content,
                            "mimeType": att.get("metadata", {}).get("mediaType", ""),
                        }
                    )
                except Exception as e:
                    logger.warning(f"Failed to download attachment: {e}")

        return downloaded
