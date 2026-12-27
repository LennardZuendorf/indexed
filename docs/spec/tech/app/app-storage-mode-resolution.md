---
type: tech
updated: 2026-12-27
applies: "src/indexed/cli/**"
---

# Storage Mode Resolution

`Global` (`~/.indexed`) vs `Local` (`./.indexed`). Resolution order:

1. CLI flag `--local` / `--global` (highest)
2. `[workspace] mode` in the global `config.toml`
3. Presence of `./.indexed/config.toml` → Local
4. Global (fallback)

Full single-source config detail: [tech/config](../config/README.md).
