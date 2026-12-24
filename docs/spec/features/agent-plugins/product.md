---
type: feature-product
feature: agent-plugins
sibling: tech.md
parent: ../../product.md
updated: 2026-12-24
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

- A host is detected by its program on PATH or its config directory.
- A re-run changes nothing, from any directory: the entry keeps its environment unless
  `--home`, `--workspace` or `INDEXED_WORKSPACE` says otherwise.
- A file or setting the user owns is never replaced without `--force`.
- The session nudge fires only when search can answer: something is indexed and an
  `indexed.toml` is at or above the project, or the pinned workspace. The grep nudge stays.
- No hook is approved for the user unless they pass `--approve-hooks`.
- Claude Desktop has no skills or hooks: MCP only.

## Unverified

Windows, interactive TUIs, the Hermes and OpenClaw gateways, Claude Desktop.

## Not in scope

New hosts beyond the nine, native marketplace packages, and wiring into `init`.
