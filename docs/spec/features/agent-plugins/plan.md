---
type: feature-plan
feature: agent-plugins
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
status: approved
---

# Feature: Agent Plugins — Plan

**Product:** [product.md](product.md) · **Tech:** [tech.md](tech.md).

| # | Unit | Check | Status |
|---|------|-------|--------|
| 1 | Skills, session nudge, manifest (`plugin.py`) | `test_install_plugin.py` | done |
| 2 | Per-host payloads | real turn per host, recorded in the plugin spec | done |
| 3 | Per-host wrapper and bare `indexed install` | `test_install_plugin.py` | done |
| 4 | pi and omp config paths | `test_install_hosts.py`, real hosts | done |
| 5 | Opt-in approval | `test_no_hook_is_approved_unless_asked` | done |
| 6 | Kept env | `test_a_rerun_keeps_the_entrys_environment` | done |
| 7 | Protected skills | `test_a_users_own_index_use_skill_is_never_touched` | done |
| 8 | A re-run from another repository keeps the pin | two-repository test with real `indexed.toml` files | done |
| 9 | Nudge only where scope resolves, in every payload; `index-create` names `indexed.toml` | shell and JS payload tests | done |
| 10 | Host verification record: exact commands and observed output | [app-agent-plugins](../../tech/app/app-agent-plugins.md) | done |
| 11 | CI smoke of bare install, re-run, remove from the built wheel | the step in `python-ci.yml`, run locally | written, not pushed: the token lacks `workflow` scope |
| 12 | Spec index row; docs say what is unverified | `docs/spec/plan.md` | done |

The PR relates to #222, #348, #351, #352 and #354 and closes none: a scoped search followed to
a result, and an upgrade from an older release, are unproven per client.
