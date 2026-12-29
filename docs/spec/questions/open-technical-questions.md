---
type: question
updated: 2026-12-27
---

# Open Technical Questions

1. **Index sharding** — handle >10M documents? Shard by source? Date range? Needs benchmarking.
2. **Embedding versioning** — model update migration? Store model version in manifest? Auto re-index?
3. **Concurrent writes** — **Answered:** collection writes take a per-collection file lock and
   publish by atomic swap. Readers hold a publication lock across
   the swap on POSIX; on Windows they can still meet one.
4. **Query caching** — cache query embeddings? Deduplicate identical queries? Invalidation?
5. **Connector reliability** — transient API failures: retry with backoff? Circuit breaker?
6. **Multi-user server mode** — DB instead of JSON files? PostgreSQL + pgvector? SQLite?
7. **CI benchmark runner stability** — **Answered, 2026-12-23:** hosted runners
   alternate CPU models, so a saved result never decides. Each job measures both
   sides on one machine; see [Benchmarking](../tech/ci-benchmarking/ci-benchmarking.md).
