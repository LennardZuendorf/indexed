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
| **Engine Selection** | ✅ Shipped | v2 is the only engine; `--engine v2` is accepted, `v1` names the upgrade command |
| **Migrate to v2** | ✅ Shipped | `indexed index migrate` — dry run, verified backup and safe resume for v1 collections |
| **Shared Collections** | ✅ Shipped | `indexed storage migrate` — stable collection ids in the global store; dry-run, resume, rollback, and `--on-collision adopt` so two projects read one on-disk index |
| **Prepare** | ✅ Shipped | `indexed init` — model and directories |
| Project setup | 📋 Planned | `indexed init` builds the sources a repository declares ([project-init](../features/project-init/product.md)) |
| Interactive TUI | 📋 Planned | Full-screen interactive mode |
| Progress Indicators | ✅ Shipped | Spinner for unknown totals, count and meter for measured progress, static lines in CI and pipes |
