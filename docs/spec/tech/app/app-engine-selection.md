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
| `--engine v1`, `config set core.engine v1` | refused, with the upgrade command |
| `INDEXED__CORE__ENGINE` or `[core] engine` already saved | warning, then v2 is used, so the upgrade command still runs |

`core.facade_config.normalize_engine_selector` is the one place that decides this.

## v1 collections

A manifest without a `version` key is a v1 collection. It is listed by `index inspect` but
not searched or updated: the answer names the collection and
`indexed index migrate --dry-run -- NAME`. A search over several collections reports it as a
failed source and still answers from the others.

`indexed index migrate NAME` re-embeds the saved chunks, checks the result, and swaps it in
under the same name. The rules it must keep:

- The original is kept byte for byte as `NAME.v1-backup`. Only `--purge-backup` removes it,
  and only when the backup and the current v2 index both verify.
- Any failure before the swap leaves the v1 collection in place.
- An interrupted upgrade resumes only if the staged index, its tracker and the backup still
  match the recorded hashes. Otherwise nothing is changed and the paths are named.
- Updates and watching continue only when the recorded source path and filters are complete
  and the path still resolves to the same directory. Otherwise the result is a searchable
  snapshot, and the user rebuilds it under a new name.
- `--from-source` rereads the files instead of the saved chunks, under the same source check.

Tests: `tests/unit/indexed/core/v2/test_migration.py` and `test_migration_safety.py`,
`tests/system/test_v2_migration_lifecycle.py`.
