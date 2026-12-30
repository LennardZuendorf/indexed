"""File-system document converter.

With the parsing upgrade the reader already yields pre-chunked content via
indexed-parsing.  The converter's job is simplified: it takes the files reader
dict and maps each content part as-is (no more RecursiveCharacterTextSplitter).
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from indexed.protocols.links import NodeKey, Reference, link_record
from indexed.utils.links import extract_references

# Their parsed parts can keep a link's text and lose its target.
_MARKDOWN = (".md", ".markdown", ".mdx")
_HTML = (".html", ".htm")


class FilesDocumentConverter:
    """Convert parsed file records to indexed documents."""

    def convert(self, document: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                "id": document["fileRelativePath"],
                "url": self._build_url(document),
                "modifiedTime": document["modifiedTime"],
                "text": self._build_document_text(document),
                "chunks": self._split_to_chunks(document),
                "links": self._links(document),
            }
        ]

    def _links(self, document: dict) -> dict:
        source = NodeKey("file", "local", document["fileFullPath"])
        url = self._build_url(document)
        refs: dict[NodeKey, Reference] = {}
        texts, is_html = self._link_texts(document)
        markdown = Path(document["fileFullPath"]).suffix.lower() in _MARKDOWN
        # One proof per target is enough.
        for text in texts:
            for ref in extract_references(
                text,
                source=source,
                field="content",
                locator=url,
                repo=None,
                is_html=is_html,
                indented_code=markdown,
            ):
                refs.setdefault(ref.target, ref)
        record = link_record(
            source,
            title=document["fileRelativePath"],
            url=url,
            updated_at=document["modifiedTime"] or None,
            refs=refs.values(),
        )
        if "declarations" in document:
            record["declarations"] = document["declarations"]
        else:
            from indexed.parsing.file_declarations import extract

            path = Path(document["fileFullPath"])
            record["declarations"] = [
                asdict(d) for d in extract(path, "\n".join(texts).encode())
            ]
        return record

    @staticmethod
    def _link_texts(document: dict) -> tuple[list[str], bool]:
        """Return the texts to read for references, and whether they are HTML."""
        path = Path(document["fileFullPath"])
        suffix = path.suffix.lower()
        if suffix not in _MARKDOWN + _HTML:
            return [part["text"] for part in document["content"]], False
        try:
            return [path.read_text(encoding="utf-8-sig")], suffix in _HTML
        except OSError, UnicodeDecodeError:
            return [], False

    def _build_document_text(self, document: dict) -> str:
        content = self._convert_to_text(
            [content_part["text"] for content_part in document["content"]], ""
        )
        return self._convert_to_text([document["fileRelativePath"], content])

    @staticmethod
    def _convert_to_text(elements: list[str], delimiter: str = "\n\n") -> str:
        return delimiter.join([e for e in elements if e]).strip()

    @staticmethod
    def _split_to_chunks(document: dict) -> list[dict]:
        chunks: list[dict] = [{"indexedData": document["fileRelativePath"]}]

        for content_part in document["content"]:
            text = content_part["text"].strip()
            if text:
                entry: dict = {"indexedData": text}
                if "metadata" in content_part and content_part["metadata"]:
                    entry["metadata"] = content_part["metadata"]
                chunks.append(entry)

        return chunks

    @staticmethod
    def _build_url(document: dict) -> str:
        return f"file://{document['fileFullPath']}"
