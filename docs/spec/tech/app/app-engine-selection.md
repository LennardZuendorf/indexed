---
type: tech
updated: 2026-12-23
applies: "src/indexed/cli/**"
---

# Engine Selection (`--engine`)

v2 is the only engine (#466). `--engine` stays on the root, `index create` and its leaf
commands so existing scripts keep working; it can only confirm v2.

| Where a v1 selector appears | Result |
|---|---|
| `--engine v1`, `config set core.engine v1` | refused; the message names `index create` |
| `INDEXED__CORE__ENGINE` or `[core] engine` already saved | warning, then v2 is used |

`core.facade_config.normalize_engine_selector` is the one place that decides this.

## v1 collections

A manifest without a `version` key is a v1 collection. It is listed by `index inspect` but
not searched, updated or removed. The error is `LegacyCollectionError`, and its remedy is:
move the directory out of the store, then run
`indexed index create <source> --collection NAME` (with `--local` for a project's own
store). `create` refuses while the v1 directory is in place, so the order matters. A search
over several collections reports it as a failed source and still answers from the others.
MCP sends the same text in the field `migration_required`, whose name is part of the
contract.

`indexed index migrate` converted such a collection until 2026-12-23
([decision](../../decisions/remove-migrate-commands.md)). Its results stay on disk:

- **An upgraded collection** has `legacyMigration` in its manifest and works like any other.
  With `liveScope: true`, update and watch run after the recorded source directory is checked
  to be the same one. Otherwise it is a searchable snapshot, and the user rebuilds it under a
  new name.
- **`NAME.v1-backup` and `.indexed-migrations/NAME`** are never listed, restored or deleted.
  A command that would conflict with one refuses, names the path and says to move it out of
  the store. An interrupted upgrade cannot be resumed: move the staged copy, and if the v1
  collection is still in place, build it again as above.

Tests: `tests/integration/test_legacy_collections.py`,
`tests/unit/indexed/core/test_collection_guard.py` and `test_engine_errors.py`.
