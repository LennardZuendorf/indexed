---
type: tech
updated: 2026-12-24
applies: "src/indexed/core/**"
---

# Embedding Strategy

**Default:** `all-MiniLM-L6-v2` — 384-dim, ~22MB, fast, good general quality.
**Alternatives:** `all-mpnet-base-v2` (768-dim, higher quality), `multi-qa-distilbert-cos-v1` (768-dim, Q&A).
**Remote:** opt-in only, see [Opt-in backends](core-backends.md).
