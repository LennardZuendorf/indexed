"""Async Outline Wiki document reader.

Sequential collection/document listing with concurrent body + attachment
fetching in windows of 100, mirroring AsyncConfluenceCloudDocumentReader.
Partial sync on top of it is in :mod:`.outline_sync`.
"""

from __future__ import annotations

import asyncio
import base64
import re
from typing import Any, Awaitable, Callable, Iterator, Optional
from urllib.parse import parse_qs, urlparse

import httpx
from loguru import logger
from indexed.utils.retry import execute_with_retry
from indexed.utils.strict_reads import (
    IncompleteReadError,
    describe_failure,
    fail_if_strict,
    fail_if_transient,
)


# Window size for concurrent body + attachment fetching
_FETCH_WINDOW = 100

# The server rejects a larger ``limit``.
_MAX_PAGE_SIZE = 100

# Regex to find inline Outline attachment URLs in Markdown
# Matches: ![alt](https://<host>/api/attachments.redirect?id=<uuid>)
_INLINE_IMAGE_RE = re.compile(
    r"!\[[^\]]*\]\((https?://[^\s)]+/api/attachments\.redirect\?[^)]+)\)"
)


class OutlineAPIError(Exception):
    """Raised when the Outline API returns an error response."""

    def __init__(
        self,
        status_code: int,
        message: str,
        url: str,
        code: str | None = None,
        response: Any = None,
    ) -> None:
        # ``code`` is Outline's ``error`` field; ``response`` carries Retry-After.
        self.code = code
        self.response = response
        self.status_code = status_code
        self.message = message
        self.url = url
        super().__init__(f"Outline API error {status_code} at {url}: {message}")


def _may_work_later(exc: BaseException) -> bool:
    """False for a lasting refusal (403, 404, ...), which counts as read."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status is None or status >= 500 or status in (401, 408, 429)


class OutlineDocumentReader:
    """Reads documents from an Outline workspace (Cloud or self-hosted).

    Pages through collections.list → documents.list sequentially, each until a
    short or empty page (``pagination.total`` may be absent), then fetches
    document bodies and attachments concurrently in sliding windows of 100.

    Args:
        base_url: Outline base URL (e.g. https://app.getoutline.com).
        api_token: Bearer token for authentication.
        collection_ids: Restrict to specific collection IDs. None = all collections.
        batch_size: Documents per API page request.
        max_concurrent_requests: Max concurrent HTTP requests in the fetch window.
        include_attachments: Download and return attachment bytes.
        download_inline_images: Extract and download inline image URLs from Markdown.
        max_attachment_size_mb: Max size per attachment to download.
        number_of_retries: Max retry attempts per request.
        retry_delay: Base delay in seconds between retries (doubles each attempt).
        verify_ssl: Verify TLS certificates (set False for self-signed CAs).
    """

    def __init__(
        self,
        base_url: str,
        api_token: str,
        collection_ids: Optional[list[str]] = None,
        batch_size: int = 50,
        max_concurrent_requests: int = 10,
        include_attachments: bool = True,
        download_inline_images: bool = True,
        ocr_enabled: bool = True,
        max_attachment_size_mb: int = 10,
        number_of_retries: int = 3,
        retry_delay: float = 1.0,
        verify_ssl: bool = True,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token
        self.collection_ids = collection_ids
        self.batch_size = batch_size
        self.max_concurrent_requests = max_concurrent_requests
        self.include_attachments = include_attachments
        self.download_inline_images = download_inline_images
        # Stored for manifest roundtrip only; OCR runs in OutlineDocumentConverter.
        self.ocr_enabled = ocr_enabled
        self.max_attachment_size_bytes = max_attachment_size_mb * 1024 * 1024
        self.number_of_retries = number_of_retries
        self.retry_delay = retry_delay
        self.verify_ssl = verify_ssl
        if not verify_ssl:
            logger.warning(
                "Outline: TLS certificate verification is DISABLED (verify_ssl=False). "
                "Your API token may be exposed to a man-in-the-middle. Only use this for "
                "trusted self-hosted instances with self-signed certificates."
            )
        # Documents whose attachments could only be read in part.
        self.partial: set[str] = set()
        self._auth_headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def read_all_documents(self) -> Iterator[dict]:
        """Yield enriched documents from the Outline workspace.

        Each yielded dict has shape:
            {
                "document": <full Outline document dict>,
                "attachments": [{"filename": str, "bytes": str, "mimeType": str, "id": str}]
            }
        """
        window: list[dict] = []
        for stub in self._iter_document_stubs():
            window.append(stub)
            if len(window) >= _FETCH_WINDOW:
                yield from self._yield_window(window)
                window = []
        if window:
            yield from self._yield_window(window)

    def get_number_of_documents(self) -> int:
        """Return total document count across targeted collections."""
        total = 0
        for cid in self._get_collection_ids_sync():
            resp = self._post_with_retry(
                f"{self.base_url}/api/documents.list",
                {
                    "collectionId": cid,
                    "status": "published",
                    "limit": 1,
                    "offset": 0,
                },
            )
            total += resp.json().get("pagination", {}).get("total", 0)
        return total

    def get_reader_details(self) -> dict:
        return {
            "type": "outline",
            "baseUrl": self.base_url,
            "collectionIds": self.collection_ids,
            "batchSize": self.batch_size,
            "includeAttachments": self.include_attachments,
            "downloadInlineImages": self.download_inline_images,
            "maxConcurrentRequests": self.max_concurrent_requests,
            "maxAttachmentSizeMb": self.max_attachment_size_bytes // (1024 * 1024),
            "verifySsl": self.verify_ssl,
            "ocrEnabled": self.ocr_enabled,
        }

    # ------------------------------------------------------------------
    # Sequential listing
    # ------------------------------------------------------------------

    def post(self, method: str, payload: dict) -> Any:
        """Call one API method and return the decoded answer."""
        return self._post_with_retry(f"{self.base_url}/api/{method}", payload).json()

    def iter_rows(self, method: str, payload: dict, page_size: int) -> Iterator[dict]:
        """Yield every row of a list method, until a short or empty page."""
        limit = min(page_size, _MAX_PAGE_SIZE)
        offset = 0
        seen: set[str] = set()
        while True:
            answer = self.post(method, {**payload, "limit": limit, "offset": offset})
            rows = self._rows(method, answer)
            new = [row for row in rows if row["id"] not in seen]
            if rows and not new:
                raise IncompleteReadError(
                    f"Outline: {method} repeated a page at position {offset}"
                )
            seen.update(row["id"] for row in new)
            yield from new
            if len(rows) < limit:
                return
            offset += len(rows)

    @staticmethod
    def _rows(method: str, answer: Any) -> list[dict]:
        rows = answer.get("data") if isinstance(answer, dict) else None
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and row.get("id") for row in rows
        ):
            raise IncompleteReadError(f"Outline: {method} returned no list of rows")
        return rows

    def collection_ids_visible(self) -> list[str]:
        """Ids of the collections the token can see; archived ones are left out."""
        return [row["id"] for row in self.iter_rows("collections.list", {}, 100)]

    def iter_collection_documents(self, collection_id: str) -> Iterator[dict]:
        """Yield the published documents of one collection, oldest first."""
        # By creation, so that an edit during the listing moves no row.
        payload = {
            "collectionId": collection_id,
            "sort": "createdAt",
            "direction": "ASC",
        }
        return self.iter_rows("documents.list", payload, self.batch_size)

    def _iter_document_stubs(self) -> Iterator[dict]:
        """Yield minimal document stubs (id, title, updatedAt, etc.) for all collections."""
        for collection_id in self._get_collection_ids_sync():
            logger.debug("Listing documents in collection {}", collection_id)
            yield from self.iter_collection_documents(collection_id)

    def _get_collection_ids_sync(self) -> list[str]:
        """Return collection IDs to index — from config or by listing all."""
        if self.collection_ids is not None:
            return self.collection_ids

        ids = self.collection_ids_visible()
        logger.info("Found {} Outline collections", len(ids))
        return ids

    # ------------------------------------------------------------------
    # Windowed async fetching
    # ------------------------------------------------------------------

    def _yield_window(self, stubs: list[dict]) -> Iterator[dict]:
        """Fetch full docs (and optionally attachments) for a window of stubs."""
        full_docs = asyncio.run(self._fetch_bodies_async(stubs))
        attachments_map: dict[int, list[dict]] = {}
        if self.include_attachments:
            attachments_map = asyncio.run(self._fetch_attachments_async(full_docs))

        for i, doc in enumerate(full_docs):
            if doc is None:
                continue
            yield {
                "document": doc,
                "attachments": attachments_map.get(i, []),
            }

    async def _fetch_bodies_async(self, stubs: list[dict]) -> list[Optional[dict]]:
        """Fetch full document bodies for a list of stubs concurrently."""
        semaphore = asyncio.Semaphore(self.max_concurrent_requests)
        async with httpx.AsyncClient(
            headers=self._auth_headers,
            timeout=30.0,
            verify=self.verify_ssl,
            limits=httpx.Limits(
                max_connections=self.max_concurrent_requests,
                max_keepalive_connections=5,
            ),
        ) as client:
            tasks = [self._fetch_body(client, semaphore, stub) for stub in stubs]
            return list(await asyncio.gather(*tasks))

    async def _fetch_body(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        stub: dict,
    ) -> Optional[dict]:
        """Fetch a single document's full body via documents.info."""
        doc_id = stub.get("id", "")
        async with semaphore:
            for attempt in range(self.number_of_retries):
                try:
                    resp = await client.post(
                        f"{self.base_url}/api/documents.info",
                        json={"id": doc_id},
                    )
                    resp.raise_for_status()
                    data = dict(resp.json().get("data", {}))
                    if not data:
                        fail_if_strict(f"Outline: no data for document {doc_id}")
                    return data
                except IncompleteReadError:
                    raise
                except Exception as exc:
                    if attempt == self.number_of_retries - 1:
                        fail_if_strict(
                            f"Outline: could not read document {doc_id}", exc
                        )
                        logger.warning(
                            "Failed to fetch body for doc {}: {}", doc_id, exc
                        )
                        return None
                    await asyncio.sleep(self.retry_delay * (2**attempt))
        return None

    def client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers=self._auth_headers,
            timeout=timeout,
            verify=self.verify_ssl,
            limits=httpx.Limits(
                max_connections=self.max_concurrent_requests,
                max_keepalive_connections=5,
            ),
            follow_redirects=True,
        )

    async def _send(self, call: Callable[[], Awaitable[Any]]) -> Any:
        """Await ``call``, waiting out rate limits (429) as the server asks."""
        for attempt in range(self.number_of_retries - 1):
            resp = await call()
            if resp.status_code != 429:
                return resp
            try:
                asked = float(resp.headers.get("Retry-After") or 0)
            except ValueError:
                asked = 0.0
            await asyncio.sleep(max(asked, self.retry_delay * (2**attempt)))
        return await call()

    async def read_document(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        doc_id: str,
    ) -> tuple[dict | None, BaseException | None]:
        """``(document, None)``, ``(None, None)`` if there is none, or a failure."""
        failure: BaseException | None = None
        async with semaphore:
            for attempt in range(self.number_of_retries):
                try:
                    resp = await self._send(
                        lambda: client.post(
                            f"{self.base_url}/api/documents.info", json={"id": doc_id}
                        )
                    )
                    if resp.status_code == 404:
                        return None, None
                    resp.raise_for_status()
                    data = resp.json().get("data")
                    if isinstance(data, dict) and data.get("id") == doc_id:
                        return data, None
                    return None, ValueError("no document in the answer")
                except Exception as exc:
                    failure = exc
                    status = getattr(getattr(exc, "response", None), "status_code", 500)
                    if status < 500 or attempt == self.number_of_retries - 1:
                        break
                    await asyncio.sleep(self.retry_delay * (2**attempt))
        return None, failure

    async def _fetch_attachments_async(
        self, docs: list[Optional[dict]]
    ) -> dict[int, list[dict]]:
        """Fetch and download attachments for all docs concurrently."""
        semaphore = asyncio.Semaphore(self.max_concurrent_requests)
        attachments_map: dict[int, list[dict]] = {}

        async with self.client(60.0) as client:
            tasks = [
                self._fetch_attachments_for_doc(client, semaphore, doc) for doc in docs
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

        for i, result in enumerate(results):
            # BaseException, not Exception: return_exceptions=True can also
            # surface asyncio.CancelledError, which is a BaseException and
            # must not fall through to the success branch below.
            if isinstance(result, BaseException):
                doc_id = (docs[i] or {}).get("id", "?")
                fail_if_strict(
                    f"Outline: could not read attachments of document {doc_id}",
                    result,
                )
                logger.warning(
                    "Failed to fetch attachments for doc {}: {}", doc_id, result
                )
                self.partial.add(doc_id)
                attachments_map[i] = []
            else:
                attachments_map[i] = result

        return attachments_map

    async def _fetch_attachments_for_doc(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        doc: Optional[dict],
    ) -> list[dict]:
        """Download all attachments for a single document."""
        if not doc:
            return []

        doc_id = doc.get("id", "")
        downloaded: list[dict] = []
        seen_ids: set[str] = set()

        # Attachments from the attachments.list endpoint
        if self.include_attachments:
            listed = await self._list_attachments(client, semaphore, doc_id)
            for att in listed:
                att_id = att.get("id", "")
                if att_id in seen_ids:
                    continue
                seen_ids.add(att_id)
                data = await self._download_attachment_by_id(
                    client,
                    semaphore,
                    att_id,
                    att.get("name", "attachment"),
                    doc_id=doc_id,
                )
                if data:
                    downloaded.append(data)

        # Inline images embedded in the Markdown body
        if self.include_attachments and self.download_inline_images:
            text = doc.get("text", "")
            base_origin = urlparse(self.base_url)
            for url in _INLINE_IMAGE_RE.findall(text):
                parsed_url = urlparse(url)
                if (parsed_url.scheme, parsed_url.netloc) != (
                    base_origin.scheme,
                    base_origin.netloc,
                ):
                    logger.warning(
                        "Skipping cross-origin inline attachment URL for doc {}: {}",
                        doc_id,
                        url,
                    )
                    continue
                att_id = self._extract_attachment_id(url)
                if att_id and att_id not in seen_ids:
                    seen_ids.add(att_id)
                    ext = self._ext_from_url(url)
                    data = await self._download_attachment_url(
                        client,
                        semaphore,
                        url,
                        f"{att_id}{ext}",
                        att_id,
                        doc_id=doc_id,
                    )
                    if data:
                        downloaded.append(data)

        return downloaded

    async def _list_attachments(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        doc_id: str,
    ) -> list[dict]:
        """Call attachments.list for a document, following every page."""
        listed: list[dict] = []
        seen: set[str] = set()
        async with semaphore:
            try:
                while True:
                    body = {
                        "documentId": doc_id,
                        "limit": _MAX_PAGE_SIZE,
                        "offset": len(listed),
                    }
                    resp = await self._send(
                        lambda: client.post(
                            f"{self.base_url}/api/attachments.list", json=body
                        )
                    )
                    resp.raise_for_status()
                    rows = list(resp.json().get("data", []))
                    new = [row for row in rows if row.get("id", "") not in seen]
                    if rows and not new:
                        raise IncompleteReadError("attachments.list repeated a page")
                    seen.update(row.get("id", "") for row in new)
                    listed.extend(new)
                    if len(rows) < _MAX_PAGE_SIZE:
                        return listed
            except Exception as exc:
                problem = f"Outline: could not list attachments of document {doc_id}"
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status == 403:
                    problem = (
                        f"Outline: attachments.list was refused for document {doc_id}; "
                        "the API key may lack the attachments:read scope"
                    )
                fail_if_strict(problem, exc)
                logger.warning("{} ({})", problem, describe_failure(exc))
                self.partial.add(doc_id)
                return listed

    async def _download_attachment_by_id(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        att_id: str,
        name: str,
        doc_id: str = "",
    ) -> Optional[dict]:
        """Download an attachment via the redirect endpoint using its ID."""
        url = f"{self.base_url}/api/attachments.redirect?id={att_id}"
        return await self._download_attachment_url(
            client, semaphore, url, name, att_id, doc_id=doc_id
        )

    async def _download_attachment_url(
        self,
        client: httpx.AsyncClient,
        semaphore: asyncio.Semaphore,
        url: str,
        filename: str,
        att_id: str,
        doc_id: str = "",
    ) -> Optional[dict]:
        """Download bytes from a URL, respecting the size cap."""
        async with semaphore:
            from .._url_guard import warn_if_off_origin

            if not warn_if_off_origin(url, self.base_url):
                return None

            try:
                resp = await self._send(lambda: client.get(url))
                resp.raise_for_status()

                content_length = int(resp.headers.get("content-length", 0))
                if content_length > self.max_attachment_size_bytes:
                    logger.warning(
                        "Skipping attachment {} ({:.1f} MB) — exceeds limit",
                        filename,
                        content_length / 1024 / 1024,
                    )
                    return None

                data = resp.content
                if len(data) > self.max_attachment_size_bytes:
                    logger.warning(
                        "Skipping attachment {} ({:.1f} MB) — exceeds limit after download",
                        filename,
                        len(data) / 1024 / 1024,
                    )
                    return None

                mime = resp.headers.get(
                    "content-type", "application/octet-stream"
                ).split(";")[0]
                return {
                    "id": att_id,
                    "filename": filename,
                    "bytes": base64.b64encode(data).decode("ascii"),
                    "mimeType": mime,
                }
            except Exception as exc:
                fail_if_transient(
                    f"Outline: could not download attachment {filename}", cause=exc
                )
                if _may_work_later(exc):
                    self.partial.add(doc_id)
                logger.warning("Failed to download attachment {}: {}", filename, exc)
                return None

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_attachment_id(url: str) -> str:
        """Extract the id query parameter from an attachments.redirect URL."""
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        ids = params.get("id", [])
        return ids[0] if ids else ""

    @staticmethod
    def _ext_from_url(url: str) -> str:
        """Guess a file extension from a URL path (empty string if none)."""
        path = urlparse(url).path
        last_segment = path.split("/")[-1]
        if "." in last_segment:
            ext = "." + last_segment.rsplit(".", 1)[-1]
            # Skip redirect endpoints — they're not file extensions
            if ext != ".redirect" and len(ext) <= 6:
                return ext
        return ".png"  # Default for Outline inline images

    def _post_with_retry(self, url: str, json: dict) -> Any:
        """POST with timeout=(5,30) and retry on transient/rate-limit errors."""
        import requests  # type: ignore[import-untyped]

        def do_request() -> Any:
            resp = requests.post(
                url,
                headers=self._auth_headers,
                json=json,
                verify=self.verify_ssl,
                timeout=(5, 30),
            )
            self._raise_for_status(resp)
            return resp

        return execute_with_retry(
            do_request,
            f"POST {url}",
            self.number_of_retries,
            self.retry_delay,
        )

    @staticmethod
    def _raise_for_status(resp: Any) -> None:
        if resp.status_code < 400:
            return
        code = None
        try:
            body = resp.json()
            code = body.get("error")
            message = body.get("message", resp.text[:200])
        except Exception:
            message = resp.text[:200]
        raise OutlineAPIError(
            status_code=resp.status_code,
            message=message,
            url=str(resp.url),
            code=code,
            response=resp,
        )
