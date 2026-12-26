"""indexed-parsing — reusable document parsing module.

Composes a file router with Docling, tree-sitter, and plaintext parsers
to provide a single ``ParsingModule.parse()`` entry-point.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from .code_chunker import CodeChunker
from .docling_parser import BadInputError, DoclingParser
from .plaintext_parser import PlaintextParser
from .router import FileRouter, ParsingStrategy
from .schema import ParsedChunk, ParsedDocument

__all__ = [
    "BadInputError",
    "ParsingModule",
    "ParsedChunk",
    "ParsedDocument",
    "FileRouter",
    "ParsingStrategy",
    "DoclingParser",
    "CodeChunker",
    "PlaintextParser",
]


class ParsingModule:
    """Facade that routes files to the correct parser."""

    def __init__(
        self,
        *,
        ocr: bool = True,
        table_structure: bool = True,
        max_tokens: int = 512,
        code_chunking: bool = True,
    ) -> None:
        self._router = FileRouter()
        self._docling = DoclingParser(
            ocr=ocr,
            table_structure=table_structure,
            max_tokens=max_tokens,
        )
        self._code = CodeChunker(max_tokens=max_tokens)
        self._plaintext = PlaintextParser(max_tokens=max_tokens)
        # ``False`` routes code extensions through PlaintextParser instead of
        # CodeChunker: same file, paragraph windows instead of AST boundaries.
        self._code_chunking = code_chunking

    def parse(self, path: Path, *, strict: bool = False) -> ParsedDocument:
        """Parse a file and return a ``ParsedDocument``.

        ``strict`` makes a failed or partial Docling conversion raise.
        """
        strategy = self._router.route(path)

        if strategy == ParsingStrategy.CODE_AST:
            if not self._code_chunking:
                return self._plaintext.parse(path)
            chunks = self._code.chunk_file(path)
            return ParsedDocument(
                file_path=str(path),
                chunks=chunks,
                metadata={
                    "format": path.suffix.lower(),
                    "size": path.stat().st_size if path.exists() else 0,
                },
            )

        if strategy == ParsingStrategy.DOCLING:
            return self._docling.parse(path, strict=strict)

        if strategy == ParsingStrategy.PLAINTEXT:
            return self._plaintext.parse(path)

        raise ValueError(f"Unsupported parsing strategy: {strategy}")

    def parse_bytes(
        self, data: bytes, filename: str, *, strict: bool = False
    ) -> ParsedDocument:
        """Parse in-memory bytes (e.g. from Confluence attachments)."""
        suffix = Path(filename).suffix
        fd, tmp_name = tempfile.mkstemp(suffix=suffix)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as tmp:
                tmp.write(data)
            doc = self.parse(tmp_path, strict=strict)
            # Replace temp path with the original filename
            doc.file_path = filename
            return doc
        finally:
            tmp_path.unlink(missing_ok=True)
