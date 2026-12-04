---
type: tech
updated: 2026-12-04
applies: "src/indexed/parsing/**"
---

# Parsing overview

Reusable parsing module shared across connectors (Files, Confluence, Outline).
Lazy-loaded to keep CLI startup fast.

**Parent: [tech.md](../../tech.md).** Consumed by [tech/connectors](../connectors/README.md).

## `CHUNKER_VERSION` — the chunker generation marker

`src/indexed/parsing/version.py` holds `CHUNKER_VERSION`, an integer naming *how*
chunks are produced (not what they are produced from). Anything that durably
remembers a document's chunks records it:

| Consumer | Where the marker lands | Effect of a mismatch |
|----------|------------------------|----------------------|
| `CacheReaderDecorator` | cache key (hashed with the reader settings) | cache miss → re-parse instead of replaying stale chunks |
| files change tracker | `state.json` (`chunker_version`) | `from_manifest` reads the whole tree once, then resumes incremental |

**Bump it whenever a change under `src/indexed/parsing/` changes the chunks
emitted for unchanged file content** — code chunker AST boundaries or comment
handling, plaintext/Docling windowing, `_model_window` clamping, the router's
extension→strategy map, or a parser version that alters extracted text. The bump
costs each existing collection one full re-chunk (on v1, one re-embed) on its next
`index update`; not bumping costs them the fix permanently, since change tracking
sees untouched files and skips them. A collection with no recorded marker counts
as a different generation, so upgrades heal themselves.

