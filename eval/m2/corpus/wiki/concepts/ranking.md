# Ranking and metrics

Orbit's default retrieval is dense: one embedding per chunk, cosine similarity, a
per-collection candidate window and a document-level result list.

## Reranking

When reranking is enabled, a cross-encoder (`ms-marco-MiniLM-L-6-v2`) rescores the
candidate window and the payload reports `score_kind` as `rerank`. Reranking costs
one model call per candidate and is off by default.

## Metrics

- **Hit rate at k** is the fraction of answerable queries with at least one
  relevant document in the first k results. A query with no results counts as a
  miss, not as an error.
- **Mean reciprocal rank (MRR)** averages `1 / rank` of the first relevant
  document over answerable queries. A miss contributes zero.
- Unanswerable queries are scored separately: a near-miss document in the top k is
  a distractor leak, not a hit.

Hybrid retrieval (BM25 plus dense fusion) is deferred; the dense and reranked
variants are the only measured baselines today.
