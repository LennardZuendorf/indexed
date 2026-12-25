---
type: tech
updated: 2026-12-24
applies: pyproject.toml
---

# Tech Stack

| Library | Version | Purpose |
|---------|---------|---------|
| **Python** | 3.14 only | Language runtime |
| **uv** | 0.5+ | Package manager |
| **LlamaIndex** | latest | Vector and document storage |
| **sentence-transformers** | latest | Embedding generation |
| **Typer** | 0.26+ | CLI framework |
| **Rich** | 15.0+ | Terminal UI |
| **FastMCP** | 4.2+, <5 | MCP server |
| **MCP Python SDK** | 2.4+, <3 | MCP sessions and protocol types |
| **Pydantic** | 2.13+ | Validation |
| **Docling / tree-sitter** | latest | Document & code parsing |
| **ruff** | [Locked in `uv.lock`](../../../uv.lock) | Linter + formatter |
| **ty** | [Pinned in `pyproject.toml`](../../../pyproject.toml) | Type checker |
| **pytest** | 9.2+ | Testing |
