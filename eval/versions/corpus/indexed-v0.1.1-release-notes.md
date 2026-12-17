---
title: Indexed v0.1.1 — release body
created: 2026-12-03
updated: 2026-12-04
type: note
tags: [indexed, release, marketing]
sources: ["repo LennardZuendorf/indexed tag v0.1.1", "gh release list -R LennardZuendorf/indexed → v0.1.1, Latest, 2026-12-03T20:09:39Z (checked 2026-12-04)"]
confidence: high
---
# Indexed v0.1.1

## Highlights

Search got a lot faster. A single `indexed index search` used to import PyTorch before it could score anything. It now runs the model's ONNX export through onnxruntime and never imports torch on the search path.

| | Before | After |
|---|---:|---:|
| One-shot CLI search | 5.3 s | 0.6 s |
| First search after a reboot | 16.4 s | 3.4 s |
| Repeated search in one process | 146 ms | 104 ms |

The first search after a reboot still takes a few seconds. That is the model file being read from disk, not Python starting up. An MCP server pays it once and then stays fast.

### One searcher per process

Every search used to build a new `SearchService`, which re-read the FAISS index and re-parsed the document mapping for each collection. Three searches meant nine index reads. The service now lives for the process, keyed on the collections root, and is rebuilt when `index update` changes the manifest.

### Existing model caches

If you downloaded the embedding model before this release, the cache had no ONNX export and search kept using torch. Indexed now downloads the missing file when it needs it, so upgrading gets the speed-up without running `indexed init` again.

### Pooled models

The ONNX backend only served the default MiniLM embedding. Choosing a Dense or CLS pooling model silently fell back to the slow path. It now reproduces the pooling configuration from `modules.json`.

## Other Changes

- `onnxruntime` is a declared dependency, so a clean install gets the fast path.
- `SearchService` is shared safely across MCP worker threads and bounded to four collection stores.

## Upgrading

Nothing to do. No new flags, no config changes, no migration. Existing collections and `indexed.toml` files work as they are.

## Known issues

- Remote Git sources are not implemented. Git support is still provenance, blame and recency re-ranking on local files.
- Install lifecycles exist for Claude Code, Codex and OpenCode. Droid, Hermes Agent and OpenClaw are untested.
- A collection can report `ok` and still contribute nothing to the ranking. The issue collection currently sits just under the default relevance floor for many queries.

[Full Changelog · `v0.1.0...v0.1.1`](https://github.com/LennardZuendorf/indexed/compare/v0.1.0...v0.1.1)

## See also
- [[entities/indexed]] — the project page this release body belongs to.
- [[entities/indexed-v0.1.0-release-notes]] — the release this one measured itself against.
- [[concepts/dogfood-scope]] — the real corpus (wiki + issues + code) the speed numbers were felt on.
