---
type: tech
updated: 2026-12-27
applies: "src/indexed/**"
---

# Architecture Overview

```text
┌─────────────────────────────────────────────────────────┐
│                   User Interfaces                        │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐     │
│  │   CLI App   │  │  MCP Server │  │  LSP Server │     │
│  │   (Typer)   │  │  (FastMCP)  │  │   (stdio)   │     │
│  └──────┬──────┘  └──────┬──────┘  └──────┬──────┘     │
└─────────┼─────────────────┼─────────────────┼───────────┘
          │                 │                 │
          └─────────────────┴─────────────────┘
                            │
          ┌─────────────────▼─────────────────┐
          │        Core Facade                 │
          │  core/engine.py                    │
          └─────────────────┬─────────────────┘
                            │
          ┌─────────────────▼─────────────────┐
          │         Engine Layer (v2)          │
          │  Services · Ingestion · Retrieval  │
          │  Links · Trail (recorded links)    │
          │  Lexical · Embedding (ONNX, torch fallback)  │
          │  LlamaIndex stores · Persist       │
          │  Opt-in remote embeddings/stores   │
          └─────────────────┬─────────────────┘
                            │
          ┌─────────────────▼─────────────────┐
          │     Infrastructure Layer           │
          │  Connectors (protocol-based)       │
          │  ConfigService (singleton)         │
          │  Utilities (logging, retry, etc.)  │
          └────────────────────────────────────┘
```

Layer detail: app → [tech/app](app/README.md); engine → [tech/core](core/README.md);
connectors → [tech/connectors](connectors/README.md); config → [tech/config](config/README.md).
