---
type: feature-tech
feature: collection-registry
sibling: product.md
parent: ../../tech.md
updated: 2026-12-23
---

# Feature: Shared Collection Registry — Tech

> **2026-12-23: the migration was removed**, with its journal, rollback, collision handling
> and every writer of the files below. See the
> [decision](../../decisions/remove-migrate-commands.md).

## Modules

| Path | Role |
|---|---|
| `src/indexed/config/collections_registry.py` | Reads the registry and the pointer file. Leaf layer: no `core` import. |
| `src/indexed/config/workspace_selection.py` | Resolves an id in `indexed.toml` through the registry. |
| `src/indexed/cli/composition.py` | `resolve_collections_context` follows the workspace pointer. |

## On-disk contract

Earlier releases wrote both files. This release only reads them.

```
~/.indexed/data/registry.json                 # registry (stable ids)
{"version": "1", "collections": [{"id": "<32 hex>", "name": "docs", "path": "collections/docs", ...}]}

<project>/.indexed/collections.json            # pointer
{"version": "1", "collections_root": "/abs/.indexed/data/collections", ...}
```

Of a registry entry, `id`, `name` and `path` are used; of a pointer, `collections_root`.
The last part of `path` is the collection name, because older releases kept the old `name`
in the record of a renamed collection. `name` counts only without a `path`. Other fields
(`engine`, `workspace`, `fingerprint`, ...) are ignored.

## Why this shape

- **A stable id is a lookup key.** The directory name is the collection name everywhere in
  the engine, so an id resolves to a name and nothing in `core` learns about ids.
- **Ids are not created any more.** An id binds one machine's store, so a file meant for
  other clones lists names. The registry stays readable because committed files list ids.
- **The pointer is still followed.** It is the only thing that routes some older workspaces
  to the shared store.

## Failure surfaces

- A registry or pointer with an unknown `version`, unparseable JSON, duplicate ids, or an
  entry without `id` or `name` → `CollectionRegistryError` (a `StorageError`), never an
  empty registry, which would report every listed id as unknown.
- A pointer whose `collections_root` has disappeared is ignored: the workspace uses its own
  storage.

## What an earlier release can have left

| On disk | Effect now |
|---|---|
| `registry-migration-<sha8>.json` under `data/` | not read; safe to delete |
| `<name>.tmp-0-relocation` beside collections | an incomplete copy; never listed, changed or deleted |
| a storage move that stopped halfway | a collection still in `<project>/.indexed/data/collections/` is not used once `indexed.toml` exists. Move its directory to `~/.indexed/data/collections/` and add its name to `use`. If that name is already there, compare the two first |

## Evidence

`tests/integration/test_collection_registry.py` and
`tests/unit/indexed/config/test_collections_registry.py`.
