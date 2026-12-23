---
type: area
updated: 2026-12-23
code: [src/indexed/core]
---

# Search

| Feature | Status | Description |
|---------|--------|-------------|
| **Semantic Search** | ✅ Shipped | Natural language queries via vector similarity |
| **Cross-Collection** | ✅ Shipped | Search across all collections simultaneously |
| **Single Collection** | ✅ Shipped | Target specific collection for focused results |
| **Relevance Scoring** | ✅ Shipped | FAISS squared-L2 ranking (lower = closer match) |
| **Result Limits** | ✅ Shipped | Configurable max results per query |
| **Multiple Formats** | ✅ Shipped | Table, card, compact, JSON output |
| **Hybrid ranking (v2)** | ✅ Shipped | Dense plus BM25; new collections still default to v1, which is dense only, until [#466](https://github.com/LennardZuendorf/indexed/pull/466) |
| **Reranking (v2)** | ✅ Shipped | Optional cross-encoder for v2 collections only (`--rerank`/`--no-rerank`); the separate reranker model must be prepared for offline use |
| **Git-aware search** | ✅ Shipped | Changed-since filtering, provenance, line blame, freshness and optional Git-signal ranking |
| **Bare identifiers** | ◑ Mostly shipped | Exact names count without backticks on v2 (#482); flags such as `--changed-since` and some single mentions still miss first place ([#477](https://github.com/LennardZuendorf/indexed/issues/477)) |
| Filters | 📋 Planned | Filter by date, source type, metadata |
| Boolean Operators | 📋 Planned | AND, OR, NOT query composition |
| Phrase Search | 📋 Planned | Exact phrase matching |
