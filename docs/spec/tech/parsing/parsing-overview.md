---
type: tech
updated: 2026-12-27
applies: "src/indexed/parsing/**"
---

# Parsing overview

Reusable parsing module shared across connectors (Files, Jira, Confluence, Outline, GitHub, Notion).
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
sees untouched files and skips them.

The heal is per source type, and only file-system collections automate it: a
collection with no recorded marker (or a disagreeing one) is re-read in full by
`FileSystemConnector.from_manifest`. Jira/Confluence/Outline/GitHub re-fetch by
`lastModifiedDocumentTime`, and Notion re-reads only new or changed pages, so for those a bump still needs a rebuild — their
parse-cache entries are invalidated, their already-indexed documents are not.
v2 shares the files path through the same `from_manifest` seam and its upsert
hash covers the ordered chunk list, so a moved chunk boundary is a different hash
(not a skipped document).
