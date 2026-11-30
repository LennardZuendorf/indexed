---
type: tech
updated: 2026-11-30
applies: "src/indexed/config/**, src/indexed/core/v2/config_models.py"
---

# Config Schema (2)

> **Note:** `[core.v1.indexing]` (`chunk_size`/`chunk_overlap`) and most of
> `[core.v1.embedding]` are currently **registered but unread** — effective
> chunking uses the embedder's token window ([Chunk-size invariant](../core/core-batching-chunk-size.md)), not `chunk_size`. Only `embedding.batch_size` and
> `[core.v1.search]` are wired today. Tracked for wiring/removal in a later
> config pass.

## `[core.v2.ranking]` — cross-source rank order (#205)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `mode` | `"dense"` \| `"hybrid"` | `"hybrid"` | How one search turns per-collection candidates into a single cross-source order. |

- `dense` is the pre-#205 behaviour: cosine only.
- `hybrid` adds a BM25 lexical retriever over the scope's chunks and fuses the
  two ranked lists. The default comes from the
  [M2 four-variant benchmark](../../eval/m2-ranking.md): it matches the strongest
  baseline's MRR (0.955) at 161 ms p50 instead of 2255 ms, with no unanswerable
  leak. Turning it off is one key:

  ```toml
  [core.v2.ranking]
  mode = "dense"
  ```

The mode is resolved once per search through `ConfigService` (the priority chain
is unchanged: defaults → `~/.indexed/config.toml` → `./.indexed/config.toml` →
`INDEXED__*` env). `engine.search(..., ranking=...)` overrides it for a single
call for harnesses; there is no CLI flag, because the product switch is this key.
Design and costs: [Cross-source search ranking](../core/core-search-ranking.md).
