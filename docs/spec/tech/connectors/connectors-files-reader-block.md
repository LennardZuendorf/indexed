---
type: tech
updated: 2026-12-02
applies: "src/indexed/connectors/**"
---

# Files Reader Block — Persisted Keys

`FilesDocumentReader.get_reader_details()` is the **single writer** of the manifest `reader`
block for `localFiles` (core calls it; `SourceConfig.reader_opts` never reaches the manifest).
`FileSystemConnector.from_manifest` must therefore read back exactly the keys it writes, or
an `update` silently reverts that option to a `FileSystemConfig` default. The contract is
whole-block: `test_files_manifest_reader_block_round_trips_every_persisted_setting` compares
create-time and update-time blocks, so adding an option without persisting it fails CI.

| Key | Source | Read back by `from_manifest` |
|-----|--------|------------------------------|
| `type` | constant `localFiles` | dispatch |
| `basePath` | `path` (absolute, normalized) | yes (required) |
| `includePatterns` | `include_patterns` (`!` negations kept) | yes |
| `excludePatterns` | `exclude_patterns` (CLI `--exclude`) | yes |
| `failFast` | `fail_fast` | yes |
| `respectGitignore` | `respect_gitignore` | yes |
| `excludedDirs` | `excluded_dirs` (defaults to `DEFAULT_EXCLUDED_DIRS`) | yes |
| `ocr` | `ocr_enabled` | yes |
| `tableStructure` | `table_structure` | yes |
| `codeChunking` | `code_chunking` | yes |
| `maxChunkTokens` | `max_chunk_tokens` | yes |
| `changeTracking` | `change_tracking` | yes |

Decision (2026-11-03): **persist and honour**, not "stop reading". `changeTracking` was read
with an `auto` fallback while nothing wrote it, so every update lost an explicit
`content_hash`/`mtime`/`none`. `codeChunking` was written nowhere and the flag never reached
`ParsingModule`; `false` now routes code extensions through the plaintext parser instead of
`CodeChunker` (see [tech/parsing](../parsing/README.md)).

Decision (2026-12-02): `excludePatterns` is **read, applied and persisted**. `--exclude` was accepted,
validated and overlaid onto `sources.files.exclude_patterns`, but `FileSystemConfig` had no such field,
so the pattern died at config binding and the collection indexed the identical tree with and without
the flag — silently. It is now a `FileSystemConfig` field threaded into the reader, written back here,
and read again by `from_manifest`, so `create` and `update` exclude the same tree. Matching semantics
live in [connectors-files-traversal](connectors-files-traversal.md).
