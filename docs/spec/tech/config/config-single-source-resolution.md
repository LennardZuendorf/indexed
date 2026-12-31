---
type: tech
updated: 2026-12-31
applies: "src/indexed/config/**"
---

# Single-Source Config Resolution

Resolves to one `config.toml` for general settings. Connector routing follows
the trust rule below.

**Mode resolution order** (`WorkspaceManager.resolve_storage_mode()`):

| Priority | Source | Example |
|----------|--------|---------|
| 1 (highest) | CLI `mode_override` | `--local` |
| 2 | Workspace preference | global config `[workspace].mode` |
| 3 | Auto-detect | local `.indexed/config.toml` exists → local |
| 4 (lowest) | Default | `"global"` |

Once resolved, `TomlStore.read_for_mode(mode)` reads the selected source. For
connector tables in local config, destinations and TLS verification come from
`~/.indexed/config.toml` or connector defaults. Local config still supplies
settings such as Jira queries and GitHub repository lists. `INDEXED__*`
variables and explicit CLI overrides apply on top.

Set custom connector hosts, API URLs and TLS verification in
`~/.indexed/config.toml` or your shell. Sources declared in `indexed.toml`
use the separate [host approval flow](../../features/project-init/tech.md#token-and-host-trust).
