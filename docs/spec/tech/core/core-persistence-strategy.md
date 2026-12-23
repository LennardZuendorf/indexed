---
type: tech
updated: 2026-12-23
applies: "src/indexed/core/**"
---

# Persistence Strategy

A collection is built in a separate directory and swapped into place by rename
(`core/v2/persist.py`), so a crash or a full disk never leaves a half-written collection.

**Durability invariants:**
- Chunks, index and vectors are persisted together on **every** mutating path — create, add,
  remove-then-add, deletions-only, and explicit-deletions — so a vector never outlives
  its chunk.
- A failed `create` **builds aside and rename-swaps** into place, so an error
  mid-run never destroys the prior collection of the same name.
- A zero-chunk batch (e.g. an empty-body document) is a **no-op**, not a crash.

On-disk layout (dirs owned by `src/indexed/config/`): [Storage Directory Structure](../config/config-storage-directory-structure.md).
