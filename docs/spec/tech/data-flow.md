---
type: tech
updated: 2026-12-27
applies: ["src/indexed/core/**", "src/indexed/connectors/**", "src/indexed/parsing/**"]
---

# Data Flow

Cross-component pipelines. Component internals: [tech/core](core/README.md),
[tech/connectors](connectors/README.md), [tech/parsing](parsing/README.md).

## Indexing Pipeline

```text
Source API → Reader → Converter → Chunker → Embedder → Indexer → Persister
```

1. **Reader** fetches documents from source (Jira API, file system, etc.)
2. **Converter** transforms to standardized `Document` objects and records their links
3. **Chunker** splits into token-window chunks (≤ embedder `max_seq_length`, 256 for the default model — never silently truncated; see [tech/parsing](parsing/README.md))
4. **Embedder** generates vectors (by default 384-dim via `all-MiniLM-L6-v2`; [other providers](core/core-backends.md) are opt-in)
5. **Indexer** stores one vector per chunk ([Vector search](core/core-vector-search.md))
6. **Persister** saves to disk atomically

## Search Pipeline

```text
Query → Embedder → Cosine + BM25 candidates → Fusion → Result Mapper → Formatter
```

1. **Embedder** converts query text to vector (same model as indexing)
2. **Candidates** come from cosine search (exact with the default store) and BM25 over the same scope
3. **Fusion** puts them in one order ([Cross-source ranking](core/core-search-ranking.md))
4. **Result Mapper** looks up chunks, documents, metadata
5. **Formatter** outputs as passages/compact/JSON
