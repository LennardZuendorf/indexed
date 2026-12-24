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
| 3 | Remote sources and failures | R4, R6, R12 | GitHub, Jira, Confluence, Outline and Notion over the mocked wire in `eval/connectors/`; one bad token leaves the others built and exits 1 | ✅ DONE |
| 4 | Offer to write the first file | R9 | Terminal, declined, piped and existing-file cases | ✅ DONE |
| 5 | `index update` follows the repository, `--all` for the store | R11 | Two projects in one store: a bare update in one leaves the other untouched; no definition behaves as before | ✅ DONE |
| 6 | Docs and acceptance | all | README quick start reaches a working MCP search; the acceptance run in product.md passes from the wheel | ✅ DONE |

## Acceptance run (2026-12-24)

The [product.md](product.md#acceptance) run, from the wheel built with `uv build` and
installed in a fresh venv on Python 3.13.18, with a temporary `HOME`, four scratch Git
repositories and fake tokens. **The remote APIs were mocked**
(`indexed.eval.connector_wire.MockApis`, loaded by a `sitecustomize.py` outside the repo,
which also answered 401 for an expired token). No real service was contacted. The wiki was
a self-hosted Outline host, so the trust gate (R12) ran too.

| Step | Observed |
|---|---|
| `init` without a terminal, repository A (files, GitHub, Outline) | Files and GitHub built; Outline failed naming `--trust-host outline.harbor.example`; exit 1 |
| Again with `--trust-host`, then `init` in repository B (own files, `use` of A's three) and in a third project | Only the missing sources built; exit 0 |
| One question per repository over `indexed-mcp run` (stdio, FastMCP client) | A: code, wiki page and issue. B: its own and A's code, the page and the issue. No collection errors |
| `init` again in A and B | Nothing built; A's and B's collections and the third one unchanged byte for byte |
| Change a file in A, bare `index update` | Three collections checked, A's code gained a chunk, MCP found the new function from A and B; "2 other collections left alone"; third project unchanged |
| Bare `index update` and `--all` in B | A's code skipped as read-only; B's own, issues and wiki checked |
| Empty store, expired GitHub token | Other two sources built, `acme-issues` failed with the 401 and `GITHUB_TOKEN`; exit 1. MCP answered from the two and reported the third `missing` |
| A fourth repository declaring `acme-api` | `conflict` naming both folders; exit 1; the collection unchanged; its MCP search does not read it |
| `index update` with the expired token after a good build | Exit 1; `acme-issues` unchanged and still searchable |
| `--write-definition` in a new repository, a changed declaration, `--rebuild-changed`, `init` outside a repository | As in [tech.md](tech.md) |

Not covered: a terminal run (the two prompts), real services, Windows and macOS.

Open, found by the run and not fixed here (both are also on `main`):

- The wheel does not import on Python 3.11 or 3.12: `collection_guard` and other context
  managers annotate `typing.Generator[None]`, which needs three arguments before 3.13.
- `index update` stops at the first source whose engine update fails, so later collections
  are not refreshed and no variable is named. R4 holds for `init`, not for `update`.

## Before slice 2

- Done: v2 is the only engine ([#466](https://github.com/LennardZuendorf/indexed/pull/466)), so new
  projects are not built on v1.
