---
type: tech
updated: 2026-12-27
applies: "src/indexed/core/**"
---

# Batching

The embedding batch size is `[core.v2.embedding] batch_size`, default 32.

## Chunk-size invariant

Every chunk must tokenize to **≤ the embedder's `max_seq_length`** (256 for the
default `all-MiniLM-L6-v2`), read live from the embedder — never a hardcoded 512.
Oversized text is split down to the token window (see [tech/parsing](../parsing/README.md))
so no content is silently truncated at embed time.
