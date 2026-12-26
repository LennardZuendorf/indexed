"""Outline Wiki document converter.

Converts Outline documents (Markdown) into indexed chunks via ParsingModule.
Mirrors UnifiedConfluenceDocumentConverter but operates on Markdown directly —
no BeautifulSoup HTML stripping needed since Outline bodies are already Markdown.
"""

from __future__ import annotations

import base64
from typing import Any, Iterator
from urllib.parse import urljoin

from loguru import logger

from indexed.protocols.links import NodeKey, link_record
from indexed.utils.links import extract_references, normalise_url


class OutlineDocumentConverter:
    """Convert Outline documents to indexed chunk format.

    Args:
        max_chunk_tokens: Maximum tokens per chunk (passed to ParsingModule).
        ocr: Enable OCR for image attachments.
        include_attachments: Whether to parse attachment bytes from the document.
        base_url: Instance URL that the API's relative links are read against.
    """

    def __init__(
        self,
        *,
        max_chunk_tokens: int = 512,
        ocr: bool = True,
        include_attachments: bool = True,
        base_url: str | None = None,
    ) -> None:
        self._base_url = base_url
        self._max_chunk_tokens = max_chunk_tokens
        self._ocr = ocr
        self._include_attachments = include_attachments
        self._parsing: Any = None

    @property
    def _parser(self) -> Any:
        """Lazy-load ParsingModule to keep CLI startup fast."""
        if self._parsing is None:
            from indexed.parsing import ParsingModule

            self._parsing = ParsingModule(
                ocr=self._ocr,
                table_structure=True,
                max_tokens=self._max_chunk_tokens,
            )
        return self._parsing

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def convert(self, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Convert an Outline document dict to indexed format.

        Args:
            document: Dict with "document" (full Outline API doc dict) and
                      "attachments" (list of downloaded attachment dicts).

        Yields:
            Single dict with id, url, modifiedTime, text, chunks, links.
        """
        doc = document["document"]

        yield {
            "id": doc["id"],
            "url": self._build_url(doc),
            "modifiedTime": self._resolve_modified_time(doc),
            "text": self._build_full_text(document),
            "chunks": self._split_to_chunks(document),
            "links": self._links(doc),
        }

    def _links(self, doc: dict) -> dict:
        url = self._build_url(doc)
        if url and self._base_url:
            url = urljoin(self._base_url, url)
        normal = normalise_url(url)
        source = NodeKey("url", "", normal or url or str(doc["id"]))
        return link_record(
            source,
            title=doc.get("title"),
            url=url or None,
            updated_at=doc.get("updatedAt") or doc.get("createdAt"),
            keys=[source] if normal else [],
            refs=[
                ref
                for field in ("title", "text")
                if doc.get(field)
                for ref in extract_references(
                    doc[field],
                    source=source,
                    field=field,
                    locator=url,
                    repo=None,
                    base=self._base_url,
                )
            ],
        )

    # ------------------------------------------------------------------
    # Text helpers
    # ------------------------------------------------------------------

    def _build_full_text(self, document: dict) -> str:
        doc = document["document"]
        title_path = self._build_title_path(doc)
        body = doc.get("text", "")
        parts = [p for p in [title_path, body] if p]
        return "\n\n".join(parts)

    @staticmethod
    def _build_title_path(doc: dict) -> str:
        """Build a breadcrumb title path using the document title."""
        # Outline's documents.info does not return ancestor titles —
        # use collectionId and title directly for now.
        # A full ancestor walk requires a pre-built title map; that
        # optimisation is deferred to a follow-up.
        return str(doc.get("title", ""))

    @staticmethod
    def _build_url(doc: dict) -> str:
        """Return the public URL for the document."""
        return str(doc.get("url", ""))

    @staticmethod
    def _resolve_modified_time(doc: dict) -> str:
        """Return a parseable ISO timestamp for indexing metadata."""
        for key in ("updatedAt", "createdAt"):
            value = doc.get(key)
            if value:
                return str(value)
        logger.warning(
            "Document {} has no updatedAt or createdAt; using epoch sentinel",
            doc.get("id", "?"),
        )
        return "1970-01-01T00:00:00+00:00"

    # ------------------------------------------------------------------
    # Chunking
    # ------------------------------------------------------------------

    def _split_to_chunks(self, document: dict) -> list[dict]:
        doc = document["document"]
        src_meta = {
            "sourceId": doc.get("id"),
            "sourceUrl": self._build_url(doc),
            "sourceUpdatedAt": self._resolve_modified_time(doc),
        }

        # First chunk: title (gives search context)
        title_path = self._build_title_path(doc)
        chunks: list[dict] = (
            [{"indexedData": title_path, "metadata": dict(src_meta)}]
            if title_path
            else []
        )

        # Chunk body via ParsingModule
        body = doc.get("text", "")
        if body:
            try:
                parsed = self._parser.parse_bytes(body.encode("utf-8"), "doc.md")
                for chunk in parsed.chunks:
                    entry: dict = {"indexedData": chunk.contextualized_text}
                    meta = dict(chunk.metadata) if chunk.metadata else {}
                    meta.update(src_meta)
                    entry["metadata"] = meta
                    chunks.append(entry)
            except Exception as exc:
                logger.warning(
                    "Failed to parse body of doc {}: {}", doc.get("id", "?"), exc
                )
                chunks.append({"indexedData": body, "metadata": dict(src_meta)})

        # Chunk attachments if enabled
        if self._include_attachments:
            chunks.extend(self._parse_attachments(document, src_meta))

        return chunks

    def _parse_attachments(self, document: dict, src_meta: dict) -> list[dict]:
        """Parse attachment bytes via ParsingModule."""
        attachment_chunks: list[dict] = []
        attachments = document.get("attachments", [])

        for att in attachments:
            filename = att.get("filename", "unknown")
            raw = att.get("bytes", "")
            if isinstance(raw, bytes):
                data = raw
            elif raw:
                try:
                    data = base64.b64decode(raw)
                except Exception:
                    logger.warning("Invalid base64 in attachment: {}", filename)
                    continue
            else:
                data = b""
            if not data:
                continue

            try:
                parsed = self._parser.parse_bytes(data, filename)
                for chunk in parsed.chunks:
                    entry: dict = {"indexedData": chunk.contextualized_text}
                    meta = dict(chunk.metadata) if chunk.metadata else {}
                    meta["attachment"] = filename
                    meta.update(src_meta)
                    entry["metadata"] = meta
                    attachment_chunks.append(entry)
            except Exception:
                logger.warning("Failed to parse attachment: {}", filename)

        return attachment_chunks
