---
type: tech
updated: 2026-12-04
applies: "src/indexed/parsing/**"
---

# Components

| Component | Role |
|-----------|------|
| **FileRouter** | Map file extension → parsing strategy (Docling, AST, plaintext, fallback) |
| **DoclingParser** | PDF/DOCX/PPTX/HTML/images via Docling, OCR (RapidOCR default) |
| **CodeChunker** | AST-aware code chunking via tree-sitter (Python, TS, JS, Java, Rust, Go, C, C++) — splits at function/class/method boundaries. A comment run *between* two chunks is folded into the chunk it introduces (it is a separator, not content), and a punctuation-only rule (`# --------`) is dropped; a leading run stays a file-header chunk. Comment markers are per language (`#` is a comment in Python but a preprocessor directive in C/C++), and a block comment counts through its unprefixed continuation lines — see `docs/spec/lessons.md`, "A chunk is a retrieval unit" |
| **PlaintextParser** | Markdown via Docling (structure-aware); other text via paragraph splitting |
| **ParsingModule** | Facade routing files to the correct parser; `code_chunking=False` sends code extensions to `PlaintextParser` (paragraph windows) instead of `CodeChunker` (AST boundaries) |
