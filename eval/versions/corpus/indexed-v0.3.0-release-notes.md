---
title: Indexed v0.3.0 release notes
created: 2026-12-06
updated: 2026-12-06
type: entity
tags: [project, delivery]
sources:
  - "GitHub release LennardZuendorf/indexed v0.3.0, published 2026-12-06T19:05:36Z, stable, tag v0.3.0 — this page is the shipped body"
  - "repo LennardZuendorf/indexed tag v0.3.0 (commit a0b7ee934f4f)"
confidence: high
---
# Indexed v0.3.0

## Highlights

`indexed install` now covers **nine agent hosts** instead of three.

| Host | Command |
| --- | --- |
| Claude Code | `indexed install claude-code` |
| Claude Desktop | `indexed install claude-desktop` |
| Codex | `indexed install codex` |
| OpenCode | `indexed install opencode` |
| Hermes | `indexed install hermes` |
| Droid | `indexed install droid` |
| OpenClaw | `indexed install openclaw` |
| Oh My Pi | `indexed install omp` |
| pi | `indexed install pi` |

Each writes into that host's own file and format — JSON, JSONC, TOML or YAML — and
merges rather than replaces, so your other servers and settings survive.

```bash
indexed install codex --dry-run   # show what would change
indexed install codex             # write it
```

Running an install twice changes nothing the second time. Uninstall removes only
Indexed's entry.

### One installer, not nine

The three existing hosts now go through the same engine as the rest, which is why
adding a host is a few lines of data rather than another copy of the same function.

Keep the server entry named `indexed`: tool names are namespaced by it
(`mcp__indexed__search`), and renaming it breaks every call an agent has learned.

## Upgrading

Nothing to do. Existing installs keep working.

## Known issues

- No Git source connector yet.
- The search output redesign — locator card, relevance meter — is not in this release
  ([#429](https://github.com/LennardZuendorf/indexed/issues/429)).

[Full Changelog · `v0.2.0...v0.3.0`](https://github.com/LennardZuendorf/indexed/compare/v0.2.0...v0.3.0)

## See also

- [[entities/indexed]] — the project, its direction and its durable failure modes.
- [[entities/indexed-v0.2.0-release-notes]] — the previous release (identity v10, the chunker and name-ordering fixes).
