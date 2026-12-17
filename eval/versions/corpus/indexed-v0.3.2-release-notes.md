---
title: Indexed v0.3.2 release notes
created: 2026-12-09
updated: 2026-12-11
type: entity
tags: [project, delivery]
sources:
  - "GitHub release LennardZuendorf/indexed v0.3.2, published 2026-12-09T17:58:42Z, stable (not pre-release), tag v0.3.2 at commit d839a89c9acd — this page is the shipped body, verified identical to the release object on 2026-12-11"
  - "repo LennardZuendorf/indexed: v0.3.2 is an ancestor of main (0 commits ahead, main has moved on since)"
confidence: high
---
# Indexed v0.3.2

## Highlights

The Claude Code plugin works now. Three defects, all on the same install path.

### It shipped nothing

Every component path in the plugin manifest was `../skills/`, `../.mcp.json`,
`../.claude/hooks/hooks.json`. Paths resolve from the plugin root, so `..` is a
traversal: the plugin installed with **no skills, no MCP server and no hook**, and
looked fine.

### It named a tool that does not exist there

Claude Code names MCP tools by server identity, and that identity differs per
install:

| install | tool |
| --- | --- |
| `indexed install claude-code` | `mcp__indexed__search` |
| the bundled plugin | `mcp__plugin_indexed_indexed__search` |

The skills and the nudge hook only ever named the bare tool. On a plugin install the
nudge pointed at a missing tool, `allowed-tools` pre-approved a missing tool, and the
real search tool was not pre-approved — so every search stopped for a prompt and the
first one failed. Both names are now documented and pre-approved, and a test derives
the scoped name from the manifest so a rename cannot ship silently.

### The hook auto-approved searches

It answered `permissionDecision: "allow"` for every Grep and Glob, waving through
searches your settings would have asked about. It now contributes context only and
never decides permission.

## Upgrading

`claude plugin update`. The plugin carries no version pin, so it updates by commit —
which is why `claude plugin validate --strict` reports one deliberate warning.

## Known issues

- No Git source connector yet.
- The search output redesign — locator card, relevance meter — is not in this release
  ([#429](https://github.com/LennardZuendorf/indexed/issues/429)).

[Full Changelog · `v0.3.1...v0.3.2`](https://github.com/LennardZuendorf/indexed/compare/v0.3.1...v0.3.2)

## See also

- [[entities/indexed]] — the project, and the 2026-12-08 entry on why the plugin shipped nothing in the first place.
- [[entities/indexed-v0.3.1-release-notes]] — the previous release (scope without `roots/list`).
- [[proposals/indexed]] — the 2026-12-10 proposal that the tool-name guard should sweep the manifest rather than a list of files, which is this release's third defect generalised.
