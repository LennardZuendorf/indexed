---
type: feature-plan
feature: agent-plugins
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
status: unapproved
---

# Feature: Agent Plugins — Plan

**Product:** [product.md](product.md) · **Tech:** [tech.md](tech.md).

| # | Unit | Check | Status |
|---|------|-------|--------|
| 1 | Skills, session nudge, manifest (`plugin.py`) | `test_install_plugin.py` | done |
| 2 | Per-host payloads | real turn against a fake model server | done |
| 3 | Per-host wrapper and bare `indexed install` | `test_install_plugin.py` | done |
| 4 | pi and omp config paths | `test_install_hosts.py`, real hosts | done |
| 5 | Opt-in approval, kept env, protected skills | `test_install_plugin.py` | done |

Open against #222: a scoped search followed to a result, and an upgrade from an older release,
on each client.
