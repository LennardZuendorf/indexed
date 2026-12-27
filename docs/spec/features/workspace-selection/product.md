---
type: feature-product
feature: workspace-selection
sibling: tech.md
parent: ../../product.md
updated: 2026-12-27
---

# Feature: Workspace Selection — Product

**Parent:** issue [#344](https://github.com/LennardZuendorf/indexed/issues/344) ·
milestone [#229](https://github.com/LennardZuendorf/indexed/issues/229) ·
spine: [#346](https://github.com/LennardZuendorf/indexed/issues/346).

## Problem

The registry gave a collection a stable id and let one workspace point at the
shared store, but the pointer is a **hidden directory** (`./.indexed/`) that a
repository cannot meaningfully review, commit or diff. The milestone's goal is
the opposite: one store at `~/.indexed/data/`, and a small **committed file** in
each repository saying which collections its commands search. Without that file
a repo either sees every collection in the store or needs its own copy — the
sprawl the global store exists to remove.

## Outcome

A repository carries one committed `indexed.toml` at its worktree root. It is a
*selection*: it names collections in the global store. A `version = 2` file may also
declare how the repository's own collections are built
([project-init](../project-init/product.md)). CLI and LSP resolve it the same way, so two clones of the same
repository search the same collections without any per-clone setup.

## Requirements

- **R1 — The definition is portable.** Two independent clones (or two worktrees)
  of the same repository resolve the identical collection selection. Nothing in
  the file is path-dependent, machine-dependent or credential-bearing.
- **R2 — It is a selection, never a store.** The file carries collection
  references and, in `version = 2`, source declarations. No collection data, no
  absolute paths, no provider keys, no per-repo cache. Removing it changes *scope*
  and nothing else. *(Amended 2026-12-23 by
  [project-init](../project-init/product.md): declarations were added.)*
- **R3 — Resolution fails closed and loud.** A malformed file, an unsupported
  version, or a reference that no longer resolves is an error naming the file,
  the offending entry and the remedy. It never silently widens to the whole
  store, and it never silently narrows to nothing. *(Amended 2026-11-26 by
  [project-search](../project-search/product.md) R4: for `index search` a
  reference that no longer resolves is reported per source in the payload —
  named, with its remedy — while the other sources still answer.)*
  *(Amended 2026-12-23: `version = 1` ignores unknown keys, `version = 2` refuses
  them.)*
  *(Amended 2026-12-02: the file itself stays fatal everywhere; a reference the
  store does not serve is fatal only for the language server. See R6.)*
- **R4 — Absence means no scope.** A directory with no definition behaves
  exactly as before: every collection in the resolved store is searched. A
  user who never writes the file loses nothing.
- **R5 — An explicit collection wins and says so.** `--collection NAME` for a
  collection outside the selection still runs (this is a default scope, not an
  access boundary — see #229's non-goal) and prints one warning line, so the
  wider scope is never silent.
- **R6 — Absence is a bootstrap state, never a lock.** A committed definition
  names the collections the repository *will* search, and a second clone's store
  does not hold them yet. The commands that act on the store — `index create`,
  `update`, `remove`, `watch` and `inspect` — therefore run anyway, and
  each entry the store cannot serve is reported as one line naming the remedy
  (`indexed index create <source> --collection <name>`). Nothing is silent: a
  command must never present a scope narrower than the file as if it were whole.
  `index search` keeps naming the missing entry per source (R3's 2026-11-26
  amendment). `init` builds a missing declared source and names a missing `use`
  entry ([project-init](../project-init/product.md) R2, R8). The language server
  keeps failing loudly on an entry the store lacks (R3), because it cannot print a
  per-entry notice; `init` or `index create` makes its next run succeed. **Names bootstrap; stable ids
  do not** — an id binds one store's registry record, so a definition that must
  travel between machines lists names (which `use` accepts by design). No second file, marker or
  hidden state records "expected absent" — the store's contents *are* that
  record. A malformed file stays fatal on every path.

## Non-goals

- **Editing a definition.** No command changes an existing `indexed.toml`. `init` and
  `index create` may offer to write a new one
  ([init-setup](../init-setup/product.md) R4, R5).
- **Per-repo settings overrides.** `[search]`/engine overrides in the definition
  are deliberately out of this slice: they must interact with `ConfigService`'s
  precedence chain, which is a separate, riskier change. The format reserves room
  (`version` gate) so adding a section later is not a breaking edit.
- **Per-request MCP scope.** A running MCP server still resolved one workspace
  from its process CWD in this feature; which workspace each request belongs to
  is [#345](https://github.com/LennardZuendorf/indexed/issues/345), shipped as
  [mcp-request-scope](../mcp-request-scope/product.md), which reads the
  `CliContext.selection` this feature puts in place.
- **A command editing the definition.** No command does. *(Until 2026-12-23
  `storage migrate` added ids; it was
  [removed](../../decisions/remove-migrate-commands.md).)* `index create` never rewrites
  `indexed.toml`: a committed file is the repository's, not a command's. The
  collection lands in the global store and the command warns that it is outside
  the repository's scope until the definition lists it.
- **Credential relocation.** `.env` stays where it is; the definition adds no
  second path to secrets.
