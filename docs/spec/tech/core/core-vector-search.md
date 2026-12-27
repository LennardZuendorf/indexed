---
type: tech
updated: 2026-12-24
applies: "src/indexed/core/**"
---

# Vector search

v2 is the only engine. By default ([other stores](core-backends.md)) LlamaIndex's `SimpleVectorStore` persists one unit-normalized
vector per chunk in `storage/default__vector_store.json`. There is no approximate index.

- **Search is exact.** `core/v2/loaded.py` reads the vectors into one numpy matrix and
  scores every chunk by cosine (higher is better). Cost and caching:
  [Performance](core-performance.md).
- **`[core.v2.search] score_threshold`** is a cosine cutoff from 0 to 1; 0 disables it. It
  replaces the v1 squared-L2 threshold, which ran the other way and does not carry over.
- **Order** comes from [hybrid ranking](core-search-ranking.md) by default.
- **Abstention is separate.** `[core.v2.search] min_relevance` is applied to unified
  relevance in `indexed.mcp.formatting.apply_relevance_floor` before the payload is built.

The FAISS engine (v1) and its dependency were removed in #466. A v1 collection must be
built again before it can be searched: [Engine Selection](../app/app-engine-selection.md).
