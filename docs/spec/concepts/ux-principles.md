---
type: concept
updated: 2026-12-27
---

# UX Principles

## Privacy First

- Never send data externally unless a remote source or backend is configured
- Embedding generation is local by default; remote providers are opt-in
- Credentials stored in .env (not config)
- No telemetry or analytics

## Fast & Minimal

- CLI startup <1s despite ML dependencies
- Search latency <1s for typical collections
- Minimal configuration required
- Sensible defaults

## Developer Experience

- Beautiful terminal output (Rich)
- One command from a fresh clone to a working search ([project-init](../features/project-init/product.md))
- Guided prompts for setup
- Clear error messages
- Excellent documentation

## Composability

- Unix philosophy (do one thing well)
- JSON output for scripting
- Standard protocols (MCP)
- Extensible connector system
