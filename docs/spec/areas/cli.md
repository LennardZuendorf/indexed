---
type: area
updated: 2026-12-27
code: [src/indexed/cli]
---

# CLI

| Feature | Status | Description |
|---------|--------|-------------|
| **Create Collections** | ✅ Shipped | `indexed index create` |
| **Search** | ✅ Shipped | `indexed index search`; `-i` browses the hits (`-i` unreleased) |
| **Trail** | ✅ Built, unreleased | `indexed index trail <collection> <path:line>`: commit, pull request and issue behind a line ([knowledge-graph](../features/knowledge-graph/design.md)) |
| **Links** | ✅ Built, unreleased | `indexed index links <node>`: what links to and from a node; `--html` writes an offline graph page |
| **Editor history** | ✅ Built, unreleased | `indexed lsp` hover adds "This line"; a code action opens its graph |
| **Update** | ✅ Shipped | `indexed index update` |
| **Inspect** | ✅ Shipped | `indexed index inspect` |
| **Remove** | ✅ Shipped | `indexed index remove` |
| **Config Management** | ✅ Shipped | `get`, `set`, `list`, `validate` commands |
| **Evidence** | ✅ Shipped | `indexed index expand`, `index navigate`, `index history search`/`open` |
| **System Info** | ✅ Shipped | `indexed --version`; `indexed info docs` and `indexed info license` (hidden `info` group) |
| **Install integrations** | ✅ Shipped | `indexed install <host>` for nine hosts (claude-code, codex, opencode, claude-desktop, hermes, openclaw, droid, omp, pi) — one descriptor-driven lifecycle each, with `--dry-run` and `--remove` |
| **Engine Selection** | ✅ Shipped | v2 is the only engine; `--engine v2` is accepted, `v1` is refused and names `index create` |
| **Shared Collections** | ✅ Shipped | Collections in the global store, selected per repository by a committed `indexed.toml`; stable ids written by earlier releases still resolve |
| **Prepare** | ✅ Shipped | `indexed init` — model, directories and the declared sources that are missing |
| Project setup | ✅ Shipped | `indexed init` (and `index create`, on a terminal) sets up the first `indexed.toml`; `init` builds every declared source; `index update` follows the repository ([project-init](../features/project-init/product.md)) |
| **Prompts and wizards** | ✅ Shipped | Bare commands ask on a terminal; never without one; `--force` is needed to remove or overwrite from a script |
| **Machine envelope** | ✅ Shipped | `--output json` prints `indexed.cli/1` ([note](../tech/app/app-cli-machine-output.md), [reference](../../reference/cli-output.md)) |
| Interactive TUI | 📋 Planned | Full-screen interactive mode |
| Progress Indicators | ✅ Shipped | Spinner for unknown totals, count and meter for measured progress, static lines in CI and pipes |
