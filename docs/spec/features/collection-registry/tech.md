---
type: feature-tech
feature: collection-registry
sibling: product.md
parent: ../../tech.md
updated: 2026-12-23
---

# Feature: Shared Collection Registry — Tech

## Modules

| Path | Role |
|---|---|
| `src/indexed/config/collections_registry.py` | Registry + pointer files and their atomic writes. Leaf layer: no `core` import. |
| `src/indexed/cli/storage/commands/_migration.py` | Plan / migrate / rollback, the per-workspace journal, fingerprints. |
| `src/indexed/cli/storage/commands/migrate.py` | Thin Typer command; renders `MigrationReport`. |
| `src/indexed/cli/storage/cli.py` | `indexed storage` group assembly. |
| `src/indexed/cli/composition.py` | `resolve_collections_context` honours the workspace pointer. |
| `src/indexed/cli/_app_setup.py` | Registers `storage` + `storage migrate` (flat and grouped). |

## On-disk contract

```
~/.indexed/data/registry.json                 # registry (stable ids)
{"version": "1", "collections": [
   {"id": "<32 hex>", "name": "docs", "engine": "1"|"2",
    "path": "collections/docs", "workspace": "/abs/project",
    "registered_at": "<iso8601Z>", "fingerprint": "<sha256>",
    "linked_workspaces": ["/abs/project", "/abs/other"]}
]}

~/.indexed/data/registry-migration-<sha8>.json  # journal, one per workspace
{"version": "1", "workspace": "/abs/project", "verify": "structural"|"hash", "started_at": ..., "completed_at": ...,
 "steps": [{"name", "engine", "source", "target", "action": "move"|"adopt",
            "fingerprint", "id", "new_id": true|false,
            "added": true|false, "state": "planned|moved|registered|linked|rolled_back"}]}

<project>/.indexed/collections.json            # pointer
{"version": "1", "collections_root": "/abs/.indexed/data/collections",
 "collections": {"docs": "<32 hex>"}}
```

`registry-migration-<sha8>.json` sits under `data/`, not under
`data/collections/`, so no discovery site has to learn a new exclusion. Ids are
`uuid4().hex`, minted once at registration and never re-derived from the name.

## Why this shape

- **A stable id is a lookup key, not a rename.** Directory name stays the
  collection name everywhere in the engine (only one `collections_path` reaches
  the facade), so the registry records the mapping id → name/path; nothing in
  `core` learns about ids yet. #344/#345 can add per-name resolution on top.
- **Reuse is explicit because the filesystem says no.** `DiskPersister._safe_join`
  realpath-refuses writes that escape the base directory and v1 discovery walks
  with `followlinks=False`, so a symlinked collection is both unwritable and
  invisible. The pointer file (read by `resolve_collections_context`, shared by
  CLI and MCP) is the honest mechanism.
- **The journal is per workspace and reconciled from disk.** A step writes its
  state AFTER the data move; a crash in between leaves `planned` with the data
  already at the target. Resume therefore compares the filesystem to the
  recorded fingerprint instead of trusting the state, and a partial cross-device
  copy (target without `manifest.json`) is discarded and retried from the intact
  source.
- **Ids are journaled before any write.** Each step records its id and whether the
  migration created it (`new_id`), so a run killed at any point resumes with the same id.
- **What rollback may delete.** Rollback deletes a shared directory, a registry record or a
  definition entry only if this migration put it there and no other workspace uses it.
  "Uses" means a link in the registry, or an unfinished journal of another workspace whose
  only complete copy is the shared one. A clone that only reads the committed id is not
  recorded anywhere, so it does not count, and its id stops resolving. A step whose
  id turns out to be registered by another workspace becomes an `adopt`. Journals from
  older releases do not say who created a record: it counts as created here only if the record names this workspace and the
  journaled fingerprint. If that is unknown, the record and the entry stay and a message
  names the id.
- **A local copy is complete or absent.** A copy goes to `<name>.tmp-0-relocation` beside
  its destination and is renamed into place; discovery skips that name, and the next run
  removes a leftover. Rollback replaces an incomplete local copy only if every file in it
  is also in the shared one, byte for byte, and refuses otherwise. Every
  refusal comes before the first collection is changed. If the run stopped at `planned`, the
  shared directory counts as the migrated data only if it has the journaled fingerprint.
  Otherwise the local copy must have it, or equal the shared one, because a killed move
  across devices can leave it half removed. If the shared copy is gone, a complete local one is accepted. `migrate` refuses while a
  rollback is unfinished. If a move between two devices is killed after its copy was
  published, rollback keeps that shared copy: it cannot tell it from another workspace's.
- **Adopt deletes; it never duplicates.** `--on-collision adopt` is only
  offered when the fingerprints match. `--verify structural` (the default) is
  manifest bytes + sorted file list with sizes — cheap on a multi-GB index, but
  two collections with the same names and sizes and different bytes are
  indistinguishable, and adopt then deletes the local one (it logs one line
  saying the structural check justified it). `--verify hash` adds a SHA-256 per
  file, streamed in 1 MiB chunks: a mismatch is a `conflict` naming the files
  that differ, adopt never deletes a local copy it has not matched, and a
  `move` is re-hashed at the target against the journaled print before it is
  registered. The mode is journaled (`"verify"`); a resume keeps it and refuses
  a different explicit `--verify` while steps are pending. Rollback of an adopt
  step copies the shared collection back and leaves it in place. It removes the registry
  record if this migration created it and no other workspace is linked.
- **A renamed collection is a new collection.** `--on-collision rename` moves the data to
  `<name>-<fingerprint8>` and registers it under that directory name, so its id opens the
  moved data and not the shared collection that has the old name. The report shows the new
  name. Older releases registered the old name, which blocks the collection that really has
  it, in every workspace. `storage migrate` corrects such a record (its id stays) before the
  journal is written and before anything moves; it refuses and names the entry if the
  directory is missing or the correct name is taken. A dry run reports the correction.
- **Dry run is read-only by construction.** `plan()` never writes; the CLI's
  dry-run path returns before the journal is created.

## Failure surfaces

- Registry/payload with an unknown `version`, unparseable JSON, duplicate ids,
  or a missing identity key → `CollectionRegistryError` (a `StorageError`),
  never an empty registry: silently forgetting ids is how a second copy gets
  created.
- Same name or id at a different path in `add()` → refused, so a resumed run cannot
  re-point an id at different bytes. The same path returns its existing record (the one with
  the requested id, if there are two), with the name corrected.
- `indexed.toml` is replaced in one step (`.indexed.toml.tmp`, then rename), with its mode
  and a symlink to it kept, so an interrupted run never leaves half a file. If the directory
  is not writable or the file is a bind mount, it is rewritten in place; a read-only file is
  refused.
- `_describe_local` goes through `engine_descriptors`, so an unclassifiable
  collection (corrupt/unknown manifest) stops the migration instead of being
  left behind while the workspace is re-pointed.
- A pointer whose `collections_root` has disappeared is ignored (fall back to
  the workspace's own storage) rather than failing every command.

## Evidence

`tests/system/test_collection_registry.py` (three acceptance tests, real
collections, real embeddings) and
`tests/unit/indexed/{config/test_collections_registry,storage/test_migration}.py`.
Each acceptance test was shown red under a targeted mutation (ignore an existing
shared copy / skip resume reconciliation / skip the rollback move).
