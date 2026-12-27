---
type: area
updated: 2026-12-27
code: [src/indexed/core]
---

# Search

| Feature | Status | Description |
|---------|--------|-------------|
| **Semantic Search** | ✅ Shipped | Natural language queries via vector similarity |
| **Cross-Collection** | ✅ Shipped | Search across all collections simultaneously |
| **Single Collection** | ✅ Shipped | Target specific collections for focused results (`-c`, repeatable) |
| **Relevance Scoring** | ✅ Shipped | Cosine similarity, 0 to 1 (higher = closer match); exact with the default store |
| **Result Limits** | ✅ Shipped | Configurable max results per query |
| **Multiple Formats** | ✅ Shipped | Ranked passages, compact, no-content and JSON output |
| **Hybrid ranking (v2)** | ✅ Shipped | Dense plus BM25, the default for every collection |
| **Reranking (v2)** | ✅ Shipped | Optional cross-encoder for v2 collections only (`--rerank`/`--no-rerank`); the separate reranker model must be prepared for offline use |
| **Git-aware search** | ✅ Shipped | Changed-since filtering, provenance, line blame, freshness and optional Git-signal ranking |
| **Bare identifiers** | ✅ Shipped | Exact names, private names and flags such as `--changed-since` count without backticks ([#477](https://github.com/LennardZuendorf/indexed/issues/477)) |
| **Trail** | ✅ Built, unreleased | `index trail <collection> <path:line or ref>`: commits, pull requests and issues behind code lines, with every missing hop named ([knowledge-graph](../features/knowledge-graph/design.md)) |
| Filters | 📋 Planned | Filter by date, source type, metadata |
| Boolean Operators | 📋 Planned | AND, OR, NOT query composition |
| Phrase Search | 📋 Planned | Exact phrase matching |
