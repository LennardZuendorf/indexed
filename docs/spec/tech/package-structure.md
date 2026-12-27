---
type: tech
updated: 2026-12-27
applies: "src/indexed/**"
---

# Package Structure

Single package, one wheel (`indexed-sh`); no workspace, no `una`:

```text
indexed/
├── src/indexed/
│   ├── cli/                  # Typer app; composition.py is the single wiring site
│   ├── mcp/                  # FastMCP server
│   ├── lsp/                  # LSP server (stdio JSON-RPC): symbols, hover, definition, references, diagnostics
│   ├── core/                 # Indexing & search engine; facade in core/engine.py
│   ├── connectors/           # Source connectors (files/jira/confluence/outline/github/notion/slack)
│   ├── config/                # Config management (ConfigService singleton)
│   ├── parsing/               # Shared parsing module (Docling, tree-sitter)
│   ├── eval/                  # Retrieval evaluation harness
│   ├── protocols/             # Typed contracts + connector protocols — the leaf
│   └── utils/                 # Shared utilities (logging, retry, batching, provenance,
│                              #   the torch-free ONNX model runtime)
└── tests/                     # Test suite
```

**Build system:** a single `hatchling` build produces one wheel.
