"""Outline's side of the partial-sync contract (:mod:`indexed.protocols.sync`).

The listing is ``documents.list`` of every selected collection; its token is
``updatedAt``. A deletion candidate is asked about with ``documents.info``, which
still answers for archived, unpublished, trashed and moved documents. A 403 never
deletes: lost access and a trashed document (read-only token) look the same.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping, Sequence, Set
from datetime import datetime
from typing import Any

from loguru import logger

from indexed.protocols import Fetched, Listing
from indexed.utils.strict_reads import IncompleteReadError, fail_if_strict

from .outline_document_reader import OutlineAPIError, OutlineDocumentReader

_WINDOW = 100

# Failures of ``documents.info`` that would hit every document.
_GLOBAL_STATUS = frozenset({401, 429, 502, 503, 504})


class OutlineSync:
    """List, fetch and confirm over one :class:`OutlineDocumentReader`."""

    def __init__(self, reader: OutlineDocumentReader) -> None:
        self._reader = reader
        # Lower-cased ids of the collections the query selects.
        self._selected: set[str] = set()

    def listing(self, known: Set[str]) -> Listing:
        self._prove_identity()
        configured = self._reader.collection_ids
        visible = self._reader.collection_ids_visible()
        missing: list[str] = []
        if configured is not None:
            seen = {c.lower() for c in visible}
            missing = [c for c in configured if c.lower() not in seen]
            visible = [c for c in configured if c.lower() in seen]
        self._selected = {c.lower() for c in configured or visible}

        items: dict[str, str] = {}
        containers: dict[str, str] = {}
        for collection_id in visible:
            for row in self._reader.iter_collection_documents(collection_id):
                if not row.get("updatedAt"):
                    raise IncompleteReadError(
                        f"Outline: no updatedAt for document {row['id']}"
                    )
                items[row["id"]] = str(row["updatedAt"])
                containers[row["id"]] = collection_id
        return Listing(items, containers, missing=frozenset(missing))

    def fetch(self, ids: Sequence[str]) -> Iterator[Fetched]:
        for start in range(0, len(ids), _WINDOW):
            yield from self._fetch_window(ids[start : start + _WINDOW])

    def confirm_gone(
        self, ids: Sequence[str], *, absent_since: Mapping[str, datetime]
    ) -> set[str]:
        if self._reader.collection_ids is None:
            # Pages of collections can skip one while they are reordered.
            self._selected |= {c.lower() for c in self._reader.collection_ids_visible()}
        gone: set[str] = set()
        for doc_id in ids:
            try:
                document = self._info(doc_id)
            except OutlineAPIError as exc:
                if exc.status_code in _GLOBAL_STATUS:
                    raise
                if (exc.status_code, exc.code) == (404, "not_found"):
                    gone.add(doc_id)
                else:
                    logger.warning(
                        "Outline: keeping document {}: HTTP {}", doc_id, exc.status_code
                    )
                continue
            if document is not None and self._left_the_query(document):
                gone.add(doc_id)
        return gone

    def container_of(self, doc_id: str, url: str) -> str | None:
        return None  # neither a document id nor its url names the collection

    def _prove_identity(self) -> None:
        try:
            answer = self._reader.post("auth.info", {})
        except OutlineAPIError as exc:
            if (exc.status_code, exc.code) != (403, "authorization_error"):
                raise
            raise IncompleteReadError(
                "Outline: auth.info was refused; the API key needs the auth.info "
                "scope (auth:read, or a global read)"
            ) from None
        data = answer.get("data") if isinstance(answer, dict) else None
        user = data.get("user") if isinstance(data, dict) else None
        if not isinstance(user, dict) or not user.get("id"):
            raise IncompleteReadError("Outline: auth.info returned no identity")

    def _info(self, doc_id: str) -> dict[str, Any] | None:
        """The document, or ``None`` if the answer does not hold it."""
        answer = self._reader.post("documents.info", {"id": doc_id})
        data = answer.get("data") if isinstance(answer, dict) else None
        if isinstance(data, dict) and data.get("id") == doc_id:
            return data
        return None

    def _left_the_query(self, document: dict[str, Any]) -> bool:
        """Whether a readable document is no longer one the listing selects."""
        if document.get("deletedAt") or document.get("archivedAt"):
            return True
        if "publishedAt" in document and not document["publishedAt"]:
            return True
        if "collectionId" not in document:
            return False
        return str(document["collectionId"]).lower() not in self._selected

    def _fetch_window(self, ids: Sequence[str]) -> Iterator[Fetched]:
        documents: list[dict | None] = []
        for doc_id, (document, failure) in zip(ids, asyncio.run(self._read(ids))):
            if failure is not None:
                fail_if_strict(f"Outline: could not read document {doc_id}", failure)
                logger.warning("Failed to read document {}: {}", doc_id, failure)
            elif document is not None and not self._left_the_query(document):
                documents.append(document)

        self._reader.partial.clear()
        attachments: dict[int, list[dict]] = {}
        if self._reader.include_attachments:
            attachments = asyncio.run(self._reader._fetch_attachments_async(documents))
        for i, document in enumerate(documents):
            assert document is not None
            yield Fetched(
                document["id"],
                {"document": document, "attachments": attachments.get(i, [])},
                complete=document["id"] not in self._reader.partial,
            )

    async def _read(
        self, ids: Sequence[str]
    ) -> list[tuple[dict | None, BaseException | None]]:
        semaphore = asyncio.Semaphore(self._reader.max_concurrent_requests)
        async with self._reader.client(30.0) as client:
            return await asyncio.gather(
                *(self._reader.read_document(client, semaphore, i) for i in ids)
            )


__all__ = ["OutlineSync"]
