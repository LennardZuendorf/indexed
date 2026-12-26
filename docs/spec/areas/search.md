---
type: area
updated: 2026-12-25
code: [src/indexed/core]
---

# Search

| Feature | Status | Description |
|---------|--------|-------------|
| **Semantic Search** | ✅ Shipped | Natural language queries via vector similarity |
| **Cross-Collection** | ✅ Shipped | Search across all collections simultaneously |
| **Single Collection** | ✅ Shipped | Target specific collection for focused results |
| **Relevance Scoring** | ✅ Shipped | Exact cosine similarity, 0 to 1 (higher = closer match) |
| **Result Limits** | ✅ Shipped | Configurable max results per query |
| **Multiple Formats** | ✅ Shipped | Ranked passages, compact, JSON output |
| **Hybrid ranking (v2)** | ✅ Shipped | Dense plus BM25, the default for every collection |
| **Reranking (v2)** | ✅ Shipped | Optional cross-encoder for v2 collections only (`--rerank`/`--no-rerank`); the separate reranker model must be prepared for offline use |
| **Git-aware search** | ✅ Shipped | Changed-since filtering, provenance, line blame, freshness and optional Git-signal ranking |
| **Bare identifiers** | ◑ Mostly shipped | Exact names count without backticks on v2 (#482); flags such as `--changed-since` and some single mentions still miss first place ([#477](https://github.com/LennardZuendorf/indexed/issues/477)) |
| **Trail** | ✅ Built, unreleased | `index trail <collection> <path:line or ref>`: commits, pull requests and issues behind code lines, with every missing hop named ([knowledge-graph](../features/knowledge-graph/design.md)) |
| Filters | 📋 Planned | Filter by date, source type, metadata |
| Boolean Operators | 📋 Planned | AND, OR, NOT query composition |
| Phrase Search | 📋 Planned | Exact phrase matching |
