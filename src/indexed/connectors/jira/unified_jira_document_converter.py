"""Unified Jira document converter supporting both Cloud and Server/DC instances.

Handles both Cloud (ADF format) and Server (plain text/HTML) automatically.
Uses ParsingModule for intelligent chunking instead of RecursiveCharacterTextSplitter.
"""

from __future__ import annotations

import re
from itertools import groupby
from typing import Any

from loguru import logger

from indexed.protocols.models import JIRA_DESCRIPTION_MARKER

_ADF_REFERENCE_NODES = frozenset(
    {
        "blockquote",
        "mention",
        "inlineCard",
        "blockCard",
        "embedCard",
        "media",
        "mediaInline",
    }
)
_QUOTE_OR_REFERENCE = re.compile(
    r"^[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)*(?:>|bq\.[ \t])"
    r"|\[(?:[~^#][^\]\r\n]+|(?:https?://|mailto:)[^\]\r\n]+|[^\]\r\n]*\|[^\]\r\n]+)\]"
    r"|\][ \t]*[(\[]|<(?:https?://|mailto:)",
    re.I | re.M,
)
_CROSS_PARAGRAPH_MARKUP = re.compile(
    r"</?(?:blockquote|q|a)\b|\{quote(?::[^}]*)?\}"
    r"|^[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)*\[[^\]\r\n]+\]:",
    re.I | re.M,
)
_MARKDOWN_FENCE = re.compile(r"^[ \t]*(?:```|~~~)", re.M)
_PARAGRAPH_BREAK = re.compile(r"\r?\n[ \t]*\r?\n")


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
            Single-element list with id, url, modifiedTime, text, chunks.
        """
        return self._convert(document, separate_description=False)

    def convert_for_v2(self, document: dict) -> list[dict]:
        """Convert while recording which chunks come from the issue description."""
        return self._convert(document, separate_description=True)

    def _convert(self, document: dict, *, separate_description: bool) -> list[dict]:
        main_info = self._build_main_ticket_info(document)
        description = self._fetch_description(document)
        comments = self._fetch_comments(document)
        body = self._join_text([description, *comments])
        chunks = [{"indexedData": main_info}]
        if separate_description:
            raw_description = document.get("fields", {}).get("description")
            chunks.extend(self._parse_description(raw_description, description.strip()))
            chunks.extend(self._parse_body(self._join_text(comments)))
        else:
            chunks.extend(self._parse_body(body))

        if self._include_attachments:
            chunks.extend(self._parse_attachments(document))

        return [
            {
                "id": document["key"],
                "url": self._build_url(document),
                "modifiedTime": document["fields"]["updated"],
                "text": self._join_text([main_info, body]),
                "chunks": chunks,
            }
        ]

    # ------------------------------------------------------------------
    # Text building (unchanged logic)
    # ------------------------------------------------------------------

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

            elif node_type in ("inlineCard", "blockCard"):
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

    def _parse_description(self, raw: Any, text: str) -> list[dict]:
        if not isinstance(raw, dict) or not self._has_adf_quote_or_reference(raw):
            return self._parse_markdown_description(text)
        if raw.get("type") in _ADF_REFERENCE_NODES:
            return self._parse_body(text)

        # The renderer flattens links and mentions, so separate containers first.
        chunks: list[dict] = []
        for ordinary, nodes in groupby(
            raw.get("content") or [], self._has_adf_quote_or_reference
        ):
            rendered = self._parse_adf_nodes(list(nodes)).strip()
            parse = self._parse_body if ordinary else self._parse_markdown_description
            chunks.extend(parse(rendered))
        return chunks

    def _has_adf_quote_or_reference(self, node: dict) -> bool:
        return (
            node.get("type") in _ADF_REFERENCE_NODES
            or any(mark.get("type") == "link" for mark in node.get("marks") or [])
            or any(
                self._has_adf_quote_or_reference(child)
                for child in node.get("content") or []
            )
        )

    def _parse_markdown_description(self, text: str) -> list[dict]:
        if _CROSS_PARAGRAPH_MARKUP.search(text):
            return self._parse_body(text)
        if not _QUOTE_OR_REFERENCE.search(text):
            return self._parse_body(text, primary=True)
        if _MARKDOWN_FENCE.search(text):
            return self._parse_body(text)

        # The parser can merge a quote or reference with the rest of its paragraph.
        chunks: list[dict] = []
        paragraphs = _PARAGRAPH_BREAK.split(text)
        for ordinary, group in groupby(
            paragraphs, key=lambda p: bool(_QUOTE_OR_REFERENCE.search(p))
        ):
            chunks.extend(
                self._parse_body(self._join_text(list(group)), primary=not ordinary)
            )
        return chunks

    def _parse_body(self, text: str, *, primary: bool = False) -> list[dict]:
        if not text:
            return []
        parsed = self._parser.parse_bytes(text.encode("utf-8"), "content.md")
        chunks: list[dict] = []
        for chunk in parsed.chunks:
            entry: dict = {"indexedData": chunk.contextualized_text}
            metadata = dict(chunk.metadata or {})
            metadata.pop(JIRA_DESCRIPTION_MARKER, None)
            if primary:
                metadata[JIRA_DESCRIPTION_MARKER] = True
            if metadata:
                entry["metadata"] = metadata
            chunks.append(entry)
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
                    meta.pop(JIRA_DESCRIPTION_MARKER, None)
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
