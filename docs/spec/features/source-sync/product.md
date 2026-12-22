---
type: feature-product
feature: source-sync
parent: ../../product.md
updated: 2026-12-22
---

# Feature: Source Sync — Product

**Status:** DRAFT. Requirements are proposed and the open decisions below need an
answer before `tech.md` and `plan.md` are written.

**Issue:** [#476](https://github.com/LennardZuendorf/indexed/issues/476) ·
builds on [workspace-selection](../workspace-selection/product.md) and
[mcp-request-scope](../mcp-request-scope/product.md).

## Problem

Indexed is for questions whose answer is spread over code, docs and tickets, often
across repositories. Setting that up is the hardest part of using it:

- `indexed.toml` names collections but not where they come from, so a second clone
  knows it needs `issues` and cannot build it.
- MCP fails closed without that file (mcp-request-scope R4), and no command creates
  it. The documented quick start therefore ends in `NoRequestScopeError`.
- Every source is created and updated by its own command.

## Outcome

A repository declares its sources once, in the committed `indexed.toml`.
`indexed sync` builds what is missing and updates what exists. CLI, MCP and LSP
then search all of it with no further setup.

```toml
version = 2

[sources.code]
type = "files"
path = "."

[sources.issues]
type = "github"
repos = ["acme/api", "acme/web"]

[sources.wiki]
type = "confluence"
url = "https://acme.atlassian.net/wiki"
query = "space = ENG"
```

The shape is illustrative; `tech.md` settles the keys.

## Requirements

- **R1 — One command from clone to answer.** In a fresh clone with an empty store and
  valid credentials, `indexed sync` builds every declared source. The next MCP search
  in that repository answers from them.
- **R2 — Declaring is selecting.** A declared source is in scope for CLI, MCP and LSP
  without being listed a second time. `[collections] use` still selects collections
  the repository does not build itself.
- **R3 — Repeat runs are incremental.** A second run updates each source from its last
  state. Changing a declaration rebuilds that source only, and says so.
- **R4 — Sources fail one at a time.** A failed source is reported with its name, cause
  and remedy. The others finish, its previous index stays searchable, and the command
  exits non-zero.
- **R5 — Never overwrite someone else's collection.** The store is shared between
  projects. A declared name that already belongs to a collection built from a different
  source is an error that names both. Two projects declaring the same source share one
  collection.
- **R6 — Portable and free of secrets.** No credentials, no absolute paths. A missing
  credential error names the variable to set.
- **R7 — Old files keep working.** A `version = 1` file resolves exactly as today. A
  release that predates `version = 2` rejects it by naming the version.
- **R8 — `init` does not block onboarding.** `indexed init` prepares models and
  directories even if declared collections are not built yet, and points to
  `indexed sync`. *(Amends workspace-selection R6, which makes `init` fail there.)*
- **R9 — A first file without hand-writing it.** In a repository without a definition,
  the command offers to create one with the local files as its first source. It never
  edits an existing file, and never writes without confirmation or an explicit flag.

## Non-goals

- Refreshing in the background
  ([#481](https://github.com/LennardZuendorf/indexed/issues/481)).
- New connectors: Notion ([#91](https://github.com/LennardZuendorf/indexed/issues/91)),
  Slack ([#479](https://github.com/LennardZuendorf/indexed/issues/479)).
- Links between sources ([knowledge graph](../../concepts/knowledge-graph.md)).
- Per-repository search or engine settings.

## Open decisions

1. **Where sources are declared.** Proposed: in `indexed.toml`, as `version = 2`, so
   there is one file to review. This amends workspace-selection R2, which allows
   collection references only.
2. **How a sibling repository is declared.** A relative path such as `../web` is simple
   but assumes a checkout layout. A Git remote is portable but waits for
   [#92](https://github.com/LennardZuendorf/indexed/issues/92). Proposed: relative paths
   first, reported as missing when absent.
3. **Removing a declaration.** Proposed: it leaves scope and the collection stays in
   the store, because another project may use it.

## Acceptance

Two repositories share one GitHub source, and each declares its own code and a wiki.
Starting from an empty store, sync both and ask one question per repository through MCP
that needs code, a page and an issue. Then sync again with one changed file, one expired
token and one name conflict, and show R3, R4 and R5.
