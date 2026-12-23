---
type: tech
updated: 2026-12-22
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

**v2 keeps the same promise in `core/v2/loaded.py`.** A collection's chunks,
vectors and term statistics are read once and reused while `manifest.json`,
`docstore.json` and `default__vector_store.json` keep their inode, mtime and
size; an update or swap changes one of them, and a load that raced a rewrite is
not cached. Retention is bounded to 50,000 chunks across collections, least
recently searched out first; a single larger collection is read per query, as
before. The query embedder is kept per process and the query is embedded once per
search. Cached objects are shared between threads and must not be mutated.

Vectors are read straight from the stored JSON (`stores.load_search_data`), not
through `StorageContext`, which decodes them float by float. Cosine is one numpy
pass with the scores the LlamaIndex retriever gave. Seven collections went from
~610 ms to 14–30 ms p50, one 10,000-chunk collection from 16.1 s to 0.13 s
([connector-suite report](../../eval/connector-suite-2026-12-22.md)). The first
query of a process still pays for reading and parsing the store.

**The one-shot CLI's cost is the import, not the search.** In a fresh process on
the real scope, `import sentence_transformers` (torch + transformers + sklearn +
accelerate) is 2.4 s of a 3.0 s run on a quiet box and 6.4 s of 7.3 s at load
average 11; the weights load in 0.1-0.2 s, the first search builds its three
searchers in 0.28 s, and a warm query is 0.04 s. A `<1s` startup therefore means
not importing `torch` on the search path, not making retrieval faster.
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
