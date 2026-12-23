---
type: feature-product
feature: collection-registry
sibling: tech.md
parent: ../../product.md
updated: 2026-12-23
---

# Feature: Shared Collection Registry — Product

**Parent:** issue [#346](https://github.com/LennardZuendorf/indexed/issues/346) ·
milestone [#229](https://github.com/LennardZuendorf/indexed/issues/229).

> **2026-12-23: the migration was removed.** `indexed storage migrate` is gone, with R2, R3,
> R4 and R6. Collections are created in the shared store and listed by name in
> [`indexed.toml`](../workspace-selection/product.md). What remains is read-only: ids that
> earlier releases wrote still resolve, and an old pointer file is still followed. See the
> [decision](../../decisions/remove-migrate-commands.md).

## Problem

A collection's identity is its directory name under one storage root. Two
projects that want the same index therefore keep two copies of it: two FAISS
indexes, two embed passes, two things to update. Copying is not even obvious —
it is what happens by default because the project-local store is the only place
a collection can live.

## Outcome

A project can use a collection in the global store instead of owning a copy. A
**stable id** written by an earlier release keeps selecting its collection. This is the spine #344 (a committed repository
definition naming collections) and #345 (per-request scope) build on; neither is
in this feature.

## Requirements

- **R1 — Reuse is real reuse.** Two project directories can use one collection
  that exists once on disk. A second copy is a failure, not an optimisation.
- **R2, R3, R4 — Removed 2026-12-23.** They covered the migration's dry run and resume,
  its rollback, and its handling of name collisions.
- **R5 — The pointer decides where commands read.** CLI and MCP resolve the
  collections root through the same function, so a pointed workspace searches
  the shared store in both surfaces.
- **R6 — Removed 2026-12-23.** It covered `--verify structural|hash`.
- **R7 — Existing ids keep working.** (2026-12-23) A stable id in `indexed.toml` resolves
  through the registry file as before. Nothing writes that file. A registry with fields
  this release does not use still loads.

## Non-goals

- Per-request scope resolution (#345) and committed repository definitions
  (#344).
- Removing the local/global storage modes (milestone #229's end state).
- Multi-user or server-side sharing: the global store is still one user's
  `~/.indexed`.

## Acceptance (from the issue)

| Requirement | Test |
|---|---|
| R1, R5, R7 | `tests/integration/test_collection_registry.py` (a name, an id and an old pointer, through the CLI) |
| R7 | `tests/unit/indexed/config/test_collections_registry.py` |
