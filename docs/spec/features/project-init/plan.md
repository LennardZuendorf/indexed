---
type: feature-plan
feature: project-init
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: Project Init — Plan

**Product:** [product.md](product.md) · **Tech:** [tech.md](tech.md) ·
issue [#476](https://github.com/LennardZuendorf/indexed/issues/476)

Milestone: [Project Setup](https://github.com/LennardZuendorf/indexed/milestone/17). Each slice is one pull request that is useful without the
next; slice 5 needs only slice 1.

| # | Slice | Requirements | Gate | Status |
|---|---|---|---|---|
| 1 | Read `version = 2`; declared names are in scope | R2, R6, R7 | CLI, MCP and LSP resolve a declared, already built collection; v1 files behave as before; bad keys, paths and secrets are refused | ✅ DONE |
| 2 | `init` builds missing sources, `files` first | R1, R3, R5, R8, R10 | Out-of-process test: empty store, fresh clone, `init`, MCP search answers; second run builds nothing; a second worktree builds its own version and leaves the first untouched | ✅ DONE |
| 3 | Remote sources and failures | R4 | GitHub, Jira, Confluence, Outline and Notion over the mocked wire in `eval/connectors/`; one bad token leaves the others built and exits 1 | ⬜ NOT STARTED |
| 4 | Offer to write the first file | R9 | Terminal, declined, piped and existing-file cases | ⬜ NOT STARTED |
| 5 | `index update` follows the repository, `--all` for the store | R11 | Two projects in one store: a bare update in one leaves the other untouched; no definition behaves as before | ⬜ NOT STARTED |
| 6 | Docs and acceptance | all | README quick start reaches a working MCP search; the acceptance run in product.md passes from the wheel | ⬜ NOT STARTED |

## Carried into slice 3

- The last part of R6 is open for Jira, Confluence and Outline: without a terminal, a missing
  credential must be an error that names the variable. Today `index create` prints "Aborted."

## Before slice 2

- Done: v2 is the only engine ([#466](https://github.com/LennardZuendorf/indexed/pull/466)), so new
  projects are not built on v1.
