---
type: feature-product
feature: project-init
parent: ../../product.md
updated: 2026-12-22
---

# Feature: Project Init — Product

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
- Every source is created by its own command, and `indexed init` only prepares the model
  and directories.

## Outcome

A repository declares its sources once, in the committed `indexed.toml`.
`indexed init` prepares the model and builds every declared source that is missing. CLI,
MCP and LSP then search all of it with no further setup. `indexed index update` refreshes
the sources afterwards, as it does today. There is no third command.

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
  valid credentials, `indexed init` prepares the model and builds every declared source.
  The next MCP search in that repository answers from them.
- **R2 — Declaring is selecting.** A declared source is in scope for CLI, MCP and LSP
  without being listed a second time. `[collections] use` still selects collections
  the repository does not build itself.
- **R3 — `init` builds, `update` refreshes.** Running `init` again builds only what is
  missing and leaves existing collections alone, so it stays safe to repeat. It names
  `indexed index update` as the way to refresh them. A source whose declaration changed is
  reported, and rebuilt only after confirmation or an explicit flag.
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
- **R8 — A missing collection is work, not an error.** `init` builds a declared source the
  store lacks. An entry under `[collections] use` that it cannot build is reported with its
  remedy, and the rest continues. *(Amends workspace-selection R6, which makes `init` fail
  there.)*
- **R9 — A first file without hand-writing it.** In a repository without a definition,
  the command offers to create one with the local files as its first source. It never
  edits an existing file, and never writes without confirmation or an explicit flag.
- **R10 — Today's use of `init` still works.** Outside a repository it prepares the model
  and directories only. Building can be skipped with a flag, like `--skip-model`. Because
  indexing can take minutes, `init` lists what it will build before it starts.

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
Starting from an empty store, run `init` in both and ask one question per repository
through MCP that needs code, a page and an issue. Run `init` again and show that nothing is
rebuilt. Change a file and show that `index update` picks it up. Repeat from an empty store
with one expired token and one name conflict, and show R4 and R5.
