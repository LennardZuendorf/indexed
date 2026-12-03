---
type: tech
updated: 2026-12-03
applies: "src/indexed/core/**"
---

# Performance

## Search latency

**Target:** <1s for 10K–100K docs. **Actual:** ~800ms (10K), ~1.5s (100K) — the
design budget. Measured real-scope numbers are in
[eval/search-latency-2026-12-02](../../eval/search-latency-2026-12-02.md).

Optimizations: searcher caching (reuse loaded FAISS indexes), memory-mapped indexes,
batch query embedding.

**The searcher cache is process-lifetime.** The functional `search()` wrapper in
`core/v1/engine/services/search_service.py` keeps one `SearchService` per
collections root, so a long-lived MCP server reuses the loaded FAISS index and
the parsed document mapping across requests instead of rebuilding them per
query. A searcher is dropped when its collection's `manifest.json` changes
(mtime_ns + size), so a rebuilt index is never served stale. Per-query cost that
is linear in corpus size is a defect, not a tuning knob: on the 1 075-document
dogfood scope this took the warm path from 3 FAISS opens per query to 3 in
total.

Retention is **bounded to four collections roots, least-recently-used first out**
(a per-request-scoped MCP server may be asked about several repositories). A
fifth root evicts the oldest service, so searching an evicted root again reloads
its indexes — the cache saves the reload for the roots a session actually works
in, it does not promise to hold every root forever.

**The one-shot CLI's cost was the import, not the search.** In a fresh process on
the real scope, `import sentence_transformers` (torch + transformers + sklearn +
accelerate) was 2.4 s of a 3.0 s run on a quiet box and 6.4 s of 7.3 s at load
average 11; the weights load in 0.1-0.2 s, the first search builds its three
searchers in 0.28 s, and a warm query is 0.04 s. A `<1s` startup therefore meant
not importing `torch` on the search path, not making retrieval faster.

**The query path is torch-free.** `core/v1/.../embeddings/onnx_encoder.py` runs
the model's ONNX export on `onnxruntime` + `tokenizers`, and `load_model` returns
it whenever the cached snapshot holds a pipeline it can reproduce exactly
(Transformer → mean Pooling → Normalize). Imports drop from ~2.2 s to ~0.09 s and
one query on the dogfood scope went from 3.2-3.4 s to 0.55-0.77 s with a
byte-identical `--json` payload. The graph is mean-pooled and L2-normalized here,
so any other pooler or an extra module (`Dense`, `WeightedLayerPooling`) makes
`find_onnx_snapshot` return `None` and the torch pipeline serve the request —
that refusal is the contract, an approximation would silently change ranking.
Agreement is pinned by a test against torch vectors (max delta 1.5e-7) and by
the cold-search budget test comparing ranked ids. The export is pre-fetched by
`indexed init`; a cache without it still works, at the torch price.
Measurements and the full split:
[eval/search-latency-2026-12-02](../../eval/search-latency-2026-12-02.md).

## Memory

Idle ~80MB; indexing ~400MB; search ~250MB (embedding model + index).
**Ordering: parsing needs a tokenizer before this acquisition runs.** On a clean
install `index create` parses (and chunk-counts) every document before the
embedder downloads the repository, so parsing fetches the tokenizer alone on a
cache miss and caches that outcome — see [tech/parsing](../parsing/README.md) § Token window &
tokenizer acquisition. `indexed init` runs this whole acquisition up front
(weights + tokenizer), so nothing after it needs the network.
