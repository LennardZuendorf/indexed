---
type: feature-tech
feature: agent-plugins
sibling: product.md
parent: ../../tech.md
updated: 2026-12-24
status: approved
---

# Feature: Agent Plugins — Tech

Constrained by [app-agent-installers](../../tech/app/app-agent-installers.md): read before
write, splice, removal takes one entry, idempotent, hooks only add context. Per-host detail:
[app-agent-plugins](../../tech/app/app-agent-plugins.md).

## Approaches

1. **Write the parts into each host's user-scope directories** (built). Offline, exact removal,
   no host program needed. A proposal for the owner.
2. Native marketplace packages per host. Six formats, needs git and each host's CLI, and Codex
   still asks for hook trust.

## Shape

`installer/plugin.py` plans skills and the nudge; `installer/agents.py` wraps each host command
and holds `install_detected`, the one call `init` could offer later. A per-host manifest keeps a
hash of each file written.
