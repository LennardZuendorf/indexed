---
type: feature-product
feature: agent-plugins
sibling: tech.md
parent: ../../product.md
updated: 2026-12-27
status: approved
---

# Feature: Agent Plugins — Product

**Status:** plan approved by the owner on 2026-12-24, after an Opus review (approve with changes).

Serves [#222](https://github.com/LennardZuendorf/indexed/issues/222), with #348, #351, #352 and
#354 ([M5 readiness](../../concepts/readiness/m5-agent-plugin-installation.md)).

## Outcome

`indexed install` gives every agent on the machine the whole plugin: MCP server, three skills
and a session-start nudge. `--dry-run` previews, `--remove` reverses.

## Requirements

### Requirement: One command for every agent (R1)

`indexed install` MUST give each detected agent (program on PATH, or config directory) the MCP
server, the three skills and a session-start nudge. `--dry-run` MUST change nothing and
`--remove` MUST reverse the install. A host that fails MUST be reported and the rest continue.
Claude Desktop has no skills or hooks: MCP only.

### Requirement: Re-runs change nothing (R2)

A re-run MUST change nothing, from any directory. The `indexed` entry keeps its environment
and every key the installer does not own, unless `--home`, `--workspace` or
`INDEXED_WORKSPACE` says otherwise.

### Requirement: The user's files stay the user's (R3)

A file or setting the user owns or edited MUST NOT be replaced or removed without `--force`.

### Requirement: The nudge only with a definition (R4)

The session nudge MUST fire only when something is indexed and an `indexed.toml` is at or above
the project or in the pinned workspace. The grep nudge stays.

Since 2026-12-27 search also answers without a definition
([init-setup](../init-setup/product.md) R1); the session nudge stays silent there.

### Requirement: No approval by default (R5)

No hook is approved for the user unless they pass `--approve-hooks`, and `--remove`
withdraws an approval.

## Unverified

Windows, interactive TUIs, the Hermes and OpenClaw gateways, Claude Desktop.

## Scope

| Owns | Does not own |
|---|---|
| Skills, session nudge, detection, bare install | MCP server behaviour, indexing, search |

## Not in scope

New hosts beyond the nine, native marketplace packages, and wiring into `init`.
