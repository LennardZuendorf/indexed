---
type: tech
updated: 2026-12-25
applies: "src/indexed/connectors/**"
---

# Change Tracking

`FileSystemConnector` supports incremental indexing via `ChangeTracker`:

| Strategy | Detection |
|----------|-----------|
| **git** | `git diff --name-status` between commits |
| **content-hash** | xxhash of contents vs stored state |
| **mtime** | modification time (faster, less reliable) |
| **auto** | git if `.git` exists, else content-hash |

State persisted as `state.json`, updated after each successful run.

**Correctness:** the git strategy is **content-hash-authoritative** — it reconciles
the diff against stored content hashes, so a file edited and then **reverted back to
its committed state** is still re-indexed (a name-status diff alone would miss it).
Git **C-quoted non-ASCII paths** (`"\303\244…"`) are unquoted to real filenames
before tracking. When there is **no HEAD** (no commits yet, or the collection was
indexed before the first commit) neither a diff nor `git status` can describe the
delta — every file is untracked — so the stored fingerprints are reconciled exactly
as the content-hash strategy does. A deleted file is therefore still reported, and
the first commit afterwards does not re-add the tree.

## `state.json` fields

| Field | Meaning |
|-------|---------|
| `last_indexed_commit` | git HEAD at the last successful run (git strategy base) |
| `file_hashes` / `file_sizes` | per-file fingerprint (content-hash strategy) |
| `last_indexed_at` | timestamp of the last successful run |
| `indexed_file_count` | number of files tracked |
| `chunker_version` | parse+chunk generation that produced the collection's chunks |

`IndexState.from_json` drops unknown keys, so a state file written by a newer (or
older) build stays readable.

**`chunker_version` is the generation stamp, not an option.** Change tracking only
sees file content, and a chunking change leaves every byte, mtime and git status
untouched — so without the stamp `index update` scopes itself to zero files and
replays the chunks the old chunker produced, forever (#422's comment-separator fix
never reached the dogfood store this way). `FileSystemConnector.from_manifest`
compares the stored stamp with [`CHUNKER_VERSION`](../parsing/parsing-overview.md);
a mismatch, or a legacy `state.json` with no stamp, drops the `specific_files`
scoping so every document is read (and re-chunked) exactly once, while deletions
still come from the old state. `post_run` then writes the current stamp and the
next update is incremental again. Never clear the cache per run instead: that turns
a sub-second update into a full re-embed.

Remote connectors do not use `ChangeTracker`; they use
[partial sync](../../features/background-refresh/tech.md#partial-sync) (`sync_state.json`).

## Notion

A modified-since cutoff cannot see a removed page, so `NotionConnector` lists what exists on
every update, builds a token per page with the help of `notion_state.json`, and uses the
partial-sync contract to read only new or changed pages and delete confirmed ones. Rules:
[Notion tech](../../features/notion-connector/tech.md#incremental-update).

## Snapshot deletions

`ConnectorRun.snapshot=True`: core deletes stored documents the read did not yield, only after a complete read. `SlackConnector` uses it.

A snapshot read is the whole source and confirms nothing with it, so it is the weakest proof of
absence — and the only way one bad read empties a collection in a single run. Two of the syncing
guard's thresholds therefore apply to it: a read that returns nothing while documents are stored,
and more than half of 20 or more documents going (`check_snapshot_deletions` in
`core/v2/sync.py`). Both raise `UnsafeDeletionError`, which leaves the index untouched and names
`indexed index update <name> --allow-deletions`. The container rules are not applied: a snapshot
run keeps no per-container state to compare against.
