---
type: tech
updated: 2026-12-23
applies: "src/indexed/config/**"
---

# Storage Directory Structure

Storage dirs owned by `src/indexed/config/` (`storage.py`). Persistence semantics:
[Persistence Strategy](../core/core-persistence-strategy.md).

```text
~/.indexed/                    # Global mode (default)
├── config.toml
├── .env                       # credentials (not in git)
└── data/collections/{name}/
    ├── manifest.json          # includes the version + engine block
    ├── state.json             # files connector only (change-tracker baseline;
    │                          #  also read by index freshness, tech/core/core-index-freshness.md)
    └── storage/               # LlamaIndex persist: docstore.json,
                               # index_store.json, default__vector_store.json

./.indexed/                    # Local mode (per-project)
├── config.toml
├── .env
├── .gitignore                 # auto-created with ".env" entry
└── data/collections/...
```

A collection with `documents/` and `indexes/` is a v1 collection, which must be
[built again](../app/app-engine-selection.md). `.indexed-locks/` holds the lock files for
changes to collections. Earlier releases can also have left `{name}.v1-backup/`,
`.indexed-migrations/` and `{name}.tmp-0-relocation/`. They are never listed as
collections and never changed or deleted.

**`.gitignore` auto-creation:** `ensure_storage_dirs(is_local=True)` creates a
`.gitignore` containing `.env` (appends `.env` if the file exists but lacks it).
Not applied to `~/.indexed/` (outside git repos).
