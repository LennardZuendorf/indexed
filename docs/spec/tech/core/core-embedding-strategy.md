---
type: tech
updated: 2026-12-03
applies: "src/indexed/core/**"
---

# Embedding Strategy

**Default:** `all-MiniLM-L6-v2` — 384-dim, ~22MB, fast, good general quality.
**Alternatives:** `all-mpnet-base-v2` (768-dim, higher quality), `multi-qa-distilbert-cos-v1` (768-dim, Q&A).

**Two encoders, one vector.** The weights exist twice in the cache — as
safetensors (torch / sentence-transformers) and as the repository's own ONNX
export — and both produce the same vectors to float32 precision (max absolute
difference 1.5e-7 over a sample, cosine 1.0). `load_model` prefers the ONNX
encoder at query time because `import sentence_transformers` costs 2.4-6.4 s for
one forward pass; see [core-performance](core-performance.md) and
[eval/search-latency-2026-12-02](../../eval/search-latency-2026-12-02.md). The
encoder that built an index and the encoder answering a query do not have to
match, which is what makes the switch safe on existing collections.
