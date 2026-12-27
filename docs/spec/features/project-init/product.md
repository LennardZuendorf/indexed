---
type: feature-product
feature: project-init
sibling: tech.md
parent: ../../product.md
updated: 2026-12-27
---

# Feature: Project Init — Product

**Tech:** [tech.md](tech.md) · **Plan:** [plan.md](plan.md)

**Status:** DONE. All six slices are built, and the acceptance run below passed from the
wheel on Python 3.13 against mocked remote APIs. One gap it found is still open, listed in
[plan.md](plan.md#acceptance-run-2026-12-24).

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
the repository's sources afterwards. There is no third command.

```toml
version = 2

[sources.acme-api]
type = "files"
path = "."

[sources.acme-issues]
type = "github"
repos = ["acme/api", "acme/web"]

[sources.acme-wiki]
type = "confluence"
url = "https://acme.atlassian.net/wiki"
query = "space = ENG"

[collections]
use = ["acme-web"]   # built by the acme/web repository
```

The table name is the collection name. Names are shared by every project on the machine, so
they should say which project they belong to: `acme-api`, not `code`.

## Requirements

- **R1 — One command from clone to answer.** In a fresh clone with an empty store and
  valid credentials, `indexed init` prepares the model and builds every declared source.
  The next MCP search in that repository answers from them.
- **R2 — Declaring is selecting.** A declared source is in scope for CLI, MCP and LSP
  without being listed a second time. `[collections] use` selects collections
  another repository builds. If one is missing, `init` names it, says to run `indexed init`
  in the repository that declares it, and carries on.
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
  collection. Another worktree or clone of a repository does not read the first checkout's
  files: it builds its own version of a declared `files` source in the same collection
  ([#494](https://github.com/LennardZuendorf/indexed/pull/494)).
- **R6 — Portable and free of secrets.** No credentials, no absolute paths. A missing
  credential error names the variable to set.
- **R7 — Old files keep working.** A `version = 1` file resolves exactly as today. A
  release that predates `version = 2` rejects it by naming the version.
- **R8 — A missing collection is work, not an error.** `init` builds a declared source the
  store lacks. *(Amends workspace-selection R6, which makes `init` fail
  there.)*
- **R9 — A first file without hand-writing it.** In a repository without a definition,
  `init` on a terminal offers to set one up: existing collections and new sources
  ([init-setup](../init-setup/product.md) R4). `--write-definition` creates one without
  asking, with the local files as its source. `index create` may make the same offer. It
  never edits an existing file, and never writes without confirmation or that flag.
- **R10 — Today's use of `init` still works.** Outside a repository it prepares the model
  and directories only, unless a person on a terminal accepts the setup offer. Building can be skipped with a flag, like `--skip-model`. Because
  indexing can take minutes, `init` lists what it will build before it starts.
- **R11 — `update` stays in the repository.** Where an `indexed.toml` applies,
  `indexed index update` without a name refreshes the collections in scope, declared and
  used ones alike, and says how many others it left alone. `--all` refreshes the whole
  store, except checkout-built collections another repository owns. Without a definition it refreshes everything, as today. A named collection is
  always updated.

- **R12 — A repository cannot choose who gets your token.** A committed `indexed.toml`
  names the host a token is sent to. Before `init` builds or rebuilds from a host that is
  new and not a public cloud service, it asks once, defaulting to no, and names the host,
  the variables and the source. Not on a terminal the source fails with the
  `--trust-host <host>` command to run. Approvals are remembered per host, outside any
  repository.

## Non-goals

- Refreshing in the background
  ([#481](https://github.com/LennardZuendorf/indexed/issues/481)).
- New connectors: Notion ([#91](https://github.com/LennardZuendorf/indexed/issues/91)),
  Slack ([#479](https://github.com/LennardZuendorf/indexed/issues/479)).
- Links between sources ([knowledge graph](../../concepts/knowledge-graph.md)).
- Per-repository search or engine settings.

## Decisions (2026-12-23)

1. **Sources are declared in `indexed.toml`**, as `version = 2`. One file to review. This
   amends workspace-selection R2, which allowed collection references only.
2. **Other repositories are referenced by collection name.** Each repository declares only
   its own sources, and another one lists the name under `[collections] use`. No folder
   layout is assumed and each source is indexed once. Declaring a Git URL can follow with
   [#92](https://github.com/LennardZuendorf/indexed/issues/92).
3. **Removing a declaration keeps the collection.** It leaves scope; the data stays in the
   store because another project may use it. `indexed index remove` deletes it.
4. **A bare `indexed index update` follows the repository.** See R11.

5. **A checkout answers from its own files** (2026-12-24). Reusing one index across
   worktrees would show an agent another checkout's paths and content, so #494's
   per-checkout versions win over reuse.

6. **Ask once per new host** (2026-12-24). A token leaves the machine for a host the
   repository picked only after the user agreed to that host once. See R12.

7. **Another repository reads the owner's latest version** (2026-12-24). A repository that
   names a checkout-built collection under `use` searches, read-only, the version its owner
   built most recently. Only the owner updates it. A repository that declares the same name
   itself is still a conflict.

## Acceptance

Two repositories each declare their own code. One also declares a GitHub source and a wiki,
and the other uses both by name.
Starting from an empty store, run `init` in both and ask one question per repository
through MCP that needs code, a page and an issue. Run `init` again and show that nothing is
rebuilt. Change a file and show that `index update` picks it up and
leaves a third project's collection alone. Repeat from an empty store
with one expired token and one name conflict, and show R4 and R5.
