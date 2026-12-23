---
type: decision
updated: 2026-12-23
---

# 2026-12-23: Both migrate commands removed

**Decision:** Remove `indexed storage migrate` (project store to shared store) and
`indexed index migrate` (v1 to v2 collection), with the journal, rollback, resume, backup and
file-writing code that only they used.
**Rationale:** Both served a one-time move that nobody still needs: the only known user has no
v1 collections left. They were the riskiest code in the CLI, since they move and delete user
data, and they kept needing fixes. An index can always be built again from its source.
**Lost:** No conversion or move without the source. An interrupted run cannot be resumed or
rolled back by a command. No new stable ids are created.
**Stays:** Ids in `indexed.toml` and old pointer files still resolve. Upgraded collections work
as before. Backups and staging directories are left alone, and a refusal says what to move.
A v1 collection gets an error with the steps to build it again. See
[Engine Selection](../tech/app/app-engine-selection.md) and
[collection-registry](../features/collection-registry/tech.md).
