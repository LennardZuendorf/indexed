---
type: feature-product
feature: agent-plugins
sibling: tech.md
parent: ../../product.md
updated: 2026-12-24
status: unapproved
---

# Feature: Agent Plugins — Product

**Status: built, not approved.** The design and plan gates have no owner approval.

Serves [#222](https://github.com/LennardZuendorf/indexed/issues/222), with #348, #351, #352 and
#354 ([M5 readiness](../../concepts/readiness/m5-agent-plugin-installation.md)).

## Outcome

`indexed install` gives every agent on the machine the whole plugin: MCP server, three skills
and a session-start nudge. `--dry-run` previews, `--remove` reverses.

## Requirements

- A host is detected by its program on PATH or its config directory.
- A re-run changes nothing, and keeps the environment the entry already has.
- A file or setting the user owns is never replaced without `--force`.
- The nudge is silent when nothing is indexed. The earlier grep nudge stays.
- No hook is approved for the user unless they pass `--approve-hooks`.
- Claude Desktop has no skills or hooks: MCP only.

## Not in scope

New hosts beyond the nine, native marketplace packages, and wiring into `init`.
