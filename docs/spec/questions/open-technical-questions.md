---
type: question
updated: 2026-12-23
---

# Open Technical Questions

1. **Index sharding** — handle >10M documents? Shard by source? Date range? Needs benchmarking.
2. **Embedding versioning** — model update migration? Store model version in manifest? Auto re-index?
3. **Concurrent writes** — no locking on collection updates today. File locking? Atomic swap?
4. **Query caching** — cache query embeddings? Deduplicate identical queries? Invalidation?
5. **Connector reliability** — transient API failures: retry with backoff? Circuit breaker?
6. **Multi-user server mode** — DB instead of JSON files? PostgreSQL + pgvector? SQLite?
7. **CI benchmark runner stability** — **Answered, 2026-12-23:** hosted runners
   alternate CPU models, so no committed baseline exists. The weekly job measures
   both sides on one machine; see [Benchmarking](../tech/ci-benchmarking/ci-benchmarking.md).
