"""Unified Jira document converter supporting both Cloud and Server/DC instances.

Handles both Cloud (ADF format) and Server (plain text/HTML) automatically.
Uses ParsingModule for intelligent chunking instead of RecursiveCharacterTextSplitter.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from loguru import logger

from indexed.protocols.links import NodeKey, link_record
from indexed.utils.links import extract_references, normalise_url

from .link_text import drop_adf_labels, scannable_wiki


class UnifiedJiraDocumentConverter:
    """Unified converter for Jira Cloud and Server/DC documents.

    Automatically detects ADF (Cloud) vs plain text (Server) content and
    uses ParsingModule for chunking.

    Args:
        max_chunk_tokens: Maximum tokens per chunk (passed to ParsingModule).
        ocr: Enable OCR for image attachments.
        include_attachments: Whether to parse attachment bytes from the document.
    """

    def __init__(
        self,
        *,
        max_chunk_tokens: int = 512,
        ocr: bool = True,
        include_attachments: bool = False,
        # Legacy params (ignored, kept for backward compat)
        chunk_size: int = 1000,
        chunk_overlap: int = 100,
    ) -> None:
        self._max_chunk_tokens = max_chunk_tokens
        self._ocr = ocr
        self._include_attachments = include_attachments
        self._parsing: Any = None  # lazy ParsingModule

    @property
    def _parser(self) -> Any:
        """Lazy-load ParsingModule to avoid heavy imports at module level."""
        if self._parsing is None:
            from indexed.parsing import ParsingModule

            self._parsing = ParsingModule(
                ocr=self._ocr,
                table_structure=True,
                max_tokens=self._max_chunk_tokens,
            )
        return self._parsing

    def convert(self, document: dict) -> list[dict]:
        """Convert a Jira document to indexed format.

        Args:
            document: Jira issue document as dictionary.

        Returns:
            Single-element list with id, url, modifiedTime, text, chunks, links.
        """
        return [
            {
                "id": document["key"],
                "url": self._build_url(document),
                "modifiedTime": document["fields"]["updated"],
                "text": self._build_document_text(document),
                "chunks": self._split_to_chunks(document),
                "links": self._links(document),
            }
        ]

    def _links(self, document: dict) -> dict:
        key, fields = document["key"], document["fields"]
        url = self._build_url(document)
        normal = normalise_url(url)
        source = NodeKey("ticket", urlsplit(normal or url).netloc, key)
        # The namespace-less key is what a bare mention in other sources targets.
        own = NodeKey("ticket", "", key)
        comments = (fields.get("comment") or {}).get("comments", [])
        texts = [
            ("summary", fields["summary"], fields["summary"]),
            ("description", *self._link_texts(fields.get("description"))),
            *(("comment", *self._link_texts(c.get("body"))) for c in comments),
        ]
        refs = [
            ref
            for field, text, original in texts
            if text
            for ref in extract_references(
                text,
                source=source,
                field=field,
                locator=url,
                repo=None,
                quote_from=original,
                indented_code=False,
            )
            if ref.target != own
        ]
        comment = fields.get("comment") or {}
        withheld = comment.get("total", 0) > len(comment.get("comments", []))
        return link_record(
            source,
            title=fields["summary"],
            url=url,
            updated_at=fields["updated"],
            keys=[own, *([NodeKey("url", "", normal)] if normal else [])],
            refs=refs,
            truncated=["comments"] if withheld else [],
        )

    def _link_texts(self, body: Any) -> tuple[str, str]:
        """Return a body without link labels, to scan, and whole, to quote."""
        if isinstance(body, dict):
            scanned = self._parse_adf_content(drop_adf_labels(body))
            return scanned, self._parse_adf_content(body)
        original = str(body) if body else ""
        return scannable_wiki(original), original

    # ------------------------------------------------------------------
    # Text building (unchanged logic)
    # ------------------------------------------------------------------

    def _build_document_text(self, document: dict) -> str:
        main_info = self._build_main_ticket_info(document)
        description_and_comments = self._fetch_description_and_comments(document)
        return self._join_text([main_info, description_and_comments])

    def _fetch_description_and_comments(self, document: dict) -> str:
        description = self._fetch_description(document)
        comments = self._fetch_comments(document)
        return self._join_text([description] + comments).strip()

    def _fetch_description(self, document: dict) -> str:
        description = document.get("fields", {}).get("description")
        if not description:
            return ""
        if isinstance(description, dict):
            return self._parse_adf_content(description)
        return str(description) if description else ""

    def _fetch_comments(self, document: dict) -> list[str]:
        comments_data = (
            document.get("fields", {}).get("comment", {}).get("comments", [])
        )
        comments: list[str] = []
        for comment in comments_data:
            body = comment.get("body")
            if not body:
                continue
            if isinstance(body, dict):
                parsed = self._parse_adf_content(body)
            else:
                parsed = str(body) if body else ""
            if parsed:
                comments.append(parsed)
        return comments

    # ------------------------------------------------------------------
    # ADF parsing (Jira Cloud specific)
    # ------------------------------------------------------------------

    def _parse_adf_content(self, adf_doc: dict) -> str:
        if not adf_doc or not isinstance(adf_doc, dict):
            return ""
        content = adf_doc.get("content", [])
        return self._parse_adf_nodes(content)

    def _parse_adf_nodes(
        self, nodes: list, depth: int = 0, block_level: bool = True
    ) -> str:
        texts: list[str] = []
        for node in nodes or []:
            node_type = node.get("type")

            if node_type == "paragraph":
                para_text = self._parse_adf_nodes(
                    node.get("content", []), depth, block_level=False
                )
                if para_text:
                    texts.append(para_text)

            elif node_type == "heading":
                heading_text = self._parse_adf_nodes(
                    node.get("content", []), depth, block_level=False
                )
                if heading_text:
                    level = node.get("attrs", {}).get("level", 1)
                    texts.append(f"{'#' * int(level)} {heading_text}")

            elif node_type in ("bulletList", "orderedList"):
                # Render each list item independently, then join siblings with
                # "\n" — the shared block_level/depth join below returns
                # "".join(...) for depth>0, which runs sibling items together
                # with no separator when rendered as one combined call.
                # orderedList numbers items 1., 2., … ; bulletList uses "-".
                ordered = node_type == "orderedList"
                item_texts = [
                    self._render_list_item(child, depth + 1, ordered=ordered, index=i)
                    for i, child in enumerate(node.get("content", []), start=1)
                ]
                list_items = "\n".join(t for t in item_texts if t)
                if list_items:
                    texts.append(list_items)

            elif node_type == "listItem":
                item_text = self._parse_adf_nodes(
                    node.get("content", []), depth, block_level=False
                )
                if item_text:
                    indent = "  " * depth
                    texts.append(f"{indent}- {item_text}")

            elif node_type == "codeBlock":
                code_text = self._parse_adf_nodes(
                    node.get("content", []), depth, block_level=False
                )
                if code_text:
                    texts.append(f"```\n{code_text}\n```")

            elif node_type == "text":
                text_content = node.get("text", "")
                for mark in node.get("marks", []) or []:
                    mark_type = mark.get("type")
                    if mark_type == "strong":
                        text_content = f"**{text_content}**"
                    elif mark_type == "em":
                        text_content = f"*{text_content}*"
                    elif mark_type == "code":
                        text_content = f"`{text_content}`"
                texts.append(text_content)

            elif node_type == "hardBreak":
                texts.append("\n")

            elif node_type == "mention":
                # Assignee/reporter mentions carry their display name in
                # attrs, not content — dropped without this (D3).
                texts.append(node.get("attrs", {}).get("text", ""))

            elif node_type in ("inlineCard", "blockCard", "embedCard"):
                # Linked URLs live in attrs; the card has no text content.
                texts.append(node.get("attrs", {}).get("url", ""))

            elif node_type == "media":
                attrs = node.get("attrs", {})
                texts.append(attrs.get("alt") or attrs.get("id", ""))

            elif node_type == "emoji":
                attrs = node.get("attrs", {})
                texts.append(attrs.get("text") or attrs.get("shortName", ""))

            elif node_type in ("date", "status"):
                attrs = node.get("attrs", {})
                texts.append(attrs.get("text") or attrs.get("timestamp", ""))

            elif "content" in node:
                nested = self._parse_adf_nodes(
                    node.get("content", []), depth, block_level
                )
                if nested:
                    texts.append(nested)

        if not block_level or depth > 0:
            return "".join(texts)
        return "\n\n".join(filter(None, texts))

    def _render_list_item(
        self, node: dict, depth: int, *, ordered: bool, index: int
    ) -> str:
        """Render one ``listItem`` under a bullet ("-") or ordinal ("N.") marker.

        Each direct child of the item (its own paragraph text, then any
        nested list) is parsed independently and the results joined with
        "\\n" — the shared block_level/depth join in ``_parse_adf_nodes``
        collapses to "" below the top level (every list item sits at
        depth > 0), which would otherwise run a nested sub-list into the
        item's own paragraph text with no separator at all.
        """
        if node.get("type") != "listItem":
            # Defensive: a list's child that isn't a listItem (malformed ADF).
            return self._parse_adf_nodes([node], depth, block_level=True)
        child_texts = [
            self._parse_adf_nodes([child], depth, block_level=False)
            for child in node.get("content", [])
        ]
        item_text = "\n".join(t for t in child_texts if t)
        if not item_text:
            return ""
        indent = "  " * depth
        marker = f"{index}." if ordered else "-"
        return f"{indent}{marker} {item_text}"

    # ------------------------------------------------------------------
    # Chunking via ParsingModule
    # ------------------------------------------------------------------

    def _split_to_chunks(self, document: dict) -> list[dict]:
        # First chunk: ticket key + summary (Jira-specific context)
        chunks: list[dict] = [{"indexedData": self._build_main_ticket_info(document)}]

        # Chunk description + comments via ParsingModule
        description_and_comments = self._fetch_description_and_comments(document)
        if description_and_comments:
            parsed = self._parser.parse_bytes(
                description_and_comments.encode("utf-8"), "content.md"
            )
            for chunk in parsed.chunks:
                entry: dict = {"indexedData": chunk.contextualized_text}
                if chunk.metadata:
                    entry["metadata"] = dict(chunk.metadata)
                chunks.append(entry)

        # Chunk attachments if present
        if self._include_attachments:
            chunks.extend(self._parse_attachments(document))

        return chunks

    def _parse_attachments(self, document: dict) -> list[dict]:
        """Parse attachment bytes via ParsingModule."""
        attachment_chunks: list[dict] = []
        attachments = document.get("attachments", [])

        for att in attachments:
            filename = att.get("filename", "unknown")
            data = att.get("bytes")
            if not data:
                continue

            try:
                parsed = self._parser.parse_bytes(data, filename)
                for chunk in parsed.chunks:
                    entry: dict = {"indexedData": chunk.contextualized_text}
                    meta = dict(chunk.metadata) if chunk.metadata else {}
                    meta["attachment"] = filename
                    entry["metadata"] = meta
                    attachment_chunks.append(entry)
            except Exception:
                logger.warning(f"Failed to parse attachment: {filename}")

        return attachment_chunks

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_main_ticket_info(document: dict) -> str:
        return f"{document['key']} : {document['fields']['summary']}"

    @staticmethod
    def _join_text(elements: list[str], delimiter: str = "\n\n") -> str:
        return delimiter.join([e for e in elements if e]).strip()

    @staticmethod
    def _build_url(document: dict) -> str:
        base_url = document["self"].split("/rest/api/")[0]
        return f"{base_url}/browse/{document['key']}"
