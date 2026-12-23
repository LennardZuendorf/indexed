---
type: tech
updated: 2026-12-23
applies: "src/indexed/core/**"
---

# Engine Components

| Component | Role |
|-----------|------|
| `core/engine.py` | The facade: every CLI, MCP and LSP call goes through it |
| `core/v2/ingestion.py` | Read → convert → chunk → embed → persist, for create and update |
| `core/v2/loaded.py` | Loads a collection for search and caches it across queries |
| `core/v2/retrieval.py`, `lexical.py`, `evidence.py` | Dense and lexical candidates, fusion, exact-word evidence |
| `core/v2/embedding/` | Embedding model, ONNX first with a torch fallback |
| `core/v2/persist.py` | Builds aside, then swaps the directory into place |
| `core/collection_guard.py` | Locks around changes to a collection, and checks for what a v1 upgrade left on disk |
