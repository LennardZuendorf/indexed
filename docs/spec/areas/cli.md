---
type: area
updated: 2026-12-23
code: [src/indexed/cli]
---

# CLI

| Feature | Status | Description |
|---------|--------|-------------|
| **Create Collections** | ✅ Shipped | `indexed index create` |
| **Search** | ✅ Shipped | `indexed index search` |
| **Update** | ✅ Shipped | `indexed index update` |
| **Inspect** | ✅ Shipped | `indexed index inspect` |
| **Remove** | ✅ Shipped | `indexed index remove` |
| **Config Management** | ✅ Shipped | `get`, `set`, `validate` commands |
| **System Info** | ✅ Shipped | `indexed --version`; `indexed info docs` and `indexed info license` (hidden `info` group) |
| **Install integrations** | ✅ Shipped | `indexed install <host>` for nine hosts (claude-code, codex, opencode, claude-desktop, hermes, openclaw, droid, omp, pi) — one descriptor-driven lifecycle each, with `--dry-run` and `--remove` |
| **Engine Selection** | ✅ Shipped | `--engine v1/v2` on `index create` (root, group, and leaf flags) — new collections only |
| **Migrate to v2** | ✅ Shipped | `indexed index migrate` — dry-run/backup/rollback-safe v1→v2 conversion |
| **Shared Collections** | ✅ Shipped | `indexed storage migrate` — stable collection ids in the global store; dry-run, resume, rollback, and `--on-collision adopt` so two projects read one on-disk index |
| **Prepare** | ✅ Shipped | `indexed init` — model and directories |
| Project setup | 📋 Planned | `indexed init` builds the sources a repository declares ([project-init](../features/project-init/product.md)) |
| Interactive TUI | 📋 Planned | Full-screen interactive mode |
| Progress Indicators | ✅ Shipped | Spinner for unknown totals, count and meter for measured progress, static lines in CI and pipes |
