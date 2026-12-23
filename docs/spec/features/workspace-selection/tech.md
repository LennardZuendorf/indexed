---
type: feature-tech
feature: workspace-selection
sibling: product.md
parent: ../../tech.md
updated: 2026-12-23
---

# Feature: Workspace Selection — Tech

**Sibling:** [product.md](product.md) · **Plan:** [plan.md](plan.md) ·
issue [#344](https://github.com/LennardZuendorf/indexed/issues/344).

## The file

```toml
# indexed.toml — commit this file. It selects collections that already live in
# the global store (~/.indexed/data). It never contains collection data.
version = 1

[collections]
use = ["indexed-docs", "8b1d2f5e6a7c4b9d0e3f2a1c8d7b6e5f"]
```

- `version` (int, required) — format version, `1` or `2`. Anything else is a loud
  error; a missing `version` is a loud error rather than an assumed default, because an
  unversioned definition cannot be migrated later.
- `[collections].use` (array of strings, required) — ordered references. An
  entry of exactly 32 lowercase hex characters is a **stable id**; anything else
  is a **collection name**. Ids win over names, and ids are the canonical form
  (`indexed storage migrate` writes ids). Names exist so the file is
  hand-authorable: the user knows `indexed-docs`, not its uuid.
- Duplicate entries (same resolved collection) are an error — a selection is a
  set and a repeated entry is a typo, not intent.

In `version = 1` nothing else is read: unknown keys are ignored so a newer
indexed's file does not break an older one.

`version = 2` adds `[sources.<name>]` tables, makes `use` optional beside them and
refuses unknown keys. Its rules are in
[project-init](../project-init/tech.md#the-file). The entries are then the declared
names followed by `use`.

## Discovery

`find_definition(workspace)` walks from the workspace directory upwards and
returns the first `indexed.toml` it finds, stopping **before** `$HOME` (a
definition must belong to a repository, not to the user's home directory). No
file found ⇒ `None` ⇒ no scope, today's behaviour (R4).

`find_git_root(workspace)` walks up to the first directory containing a `.git`
entry (a directory, or a *file* — inside a linked worktree `.git` is a file).
It answers a different question — *where the definition belongs* — and is used by
`indexed storage migrate` to write the file, not by resolution. A workspace
outside Git has no portable home for a definition, so `storage migrate` refuses
it with `MigrationError` naming the remedy rather than writing `indexed.toml`
somewhere a second clone would never look.

## Resolution and precedence

`resolve_collections_context` (`cli/composition.py`) is the single storage
resolver for CLI, LSP and MCP, so the definition is honoured once, there:

| Order | Source | Store used | Selection |
|---|---|---|---|
| 1 | `indexed.toml` found from the workspace | always the **global** root | its entries |
| 2 | legacy `./.indexed/collections.json` (deprecated) | the pointer's root | none (unfiltered) |
| 3 | storage mode (`--local` or global) | resolved mode root | none |

A definition always means the global store: the milestone's whole point is that
no repository owns a collection directory. It pins the **whole** store, so
`caches_path` is the global one too — mixing global collections with local
document caches would look for cache entries the store never wrote. `--local`
alongside a definition is therefore ignored, and one warning line says so;
silently overriding an explicit flag would be worse than the noise. The warning
fires only for an explicit `--local` flag, never for a local mode that came from
a saved preference or auto-detection, so a local workspace is not noisy.

Notices are **data on `CliContext.warnings`**, not prints: the resolver runs
twice per human search (`search` itself, then
`display_storage_mode_for_command`) and `indexed lsp` must never write to
stdout. Each command that owns an output stream decides where the line goes:
`print_info` on the console in human mode, `typer.echo(..., err=True)` under
`--json`/`--simple-output`, and `loguru` for the language server (stderr).

## Fail-closed rules (R3)

The **file** is fatal on every path — `WorkspaceSelectionError` (a `StorageError`)
for each of:

- file unreadable or not valid TOML (the message gives the position, never the
  parser's reason, which can quote the file; both versions);
- `version` missing or not `1` or `2`;
- in `version = 1`, `[collections].use` missing, empty, or not a list of non-empty
  strings; in `version = 2`, any rule in
  [project-init](../project-init/tech.md#the-file);
- two entries resolving to the same collection.

A **resolved entry the store does not serve** (the collection is absent,
registered but moved, or deleted), and a stable id the shared registry does not
know, follow the same rule: fatal only where nothing can report them —
`load_selection(strict=True)`, which today is `indexed lsp`. Every other consumer
resolves with `strict=False` and gets the entry back as `UnresolvedEntry` data,
because silently dropping it would narrow the scope without saying so:

| Consumer | How the absence surfaces |
|---|---|
| `index search`, `index expand`, MCP tools | per source in the payload, `sources[].status = "missing"` (#340 R4) |
| `index create`/`update`/`remove`/`watch`/`migrate`/`inspect` | one `report_selection_notices` line naming the entry and its remedy |
| `index lsp`, `index init` | the fatal `WorkspaceSelectionError` above — neither has a per-entry notice channel (#340 review: `init` must not print "Setup complete" past a broken selection) |

Every message names the definition file, the offending entry, and the remedy
(`indexed index create <source> --collection <name>` first, with the type filled in
for a declared source, then
`indexed index inspect` for the store's real names and ids — there is no
`indexed collection list`). Errors propagate: there is no fallback to an
unfiltered store and no fallback to an empty result. A malformed definition
never degrades into a wider or narrower scope.

## Bootstrap (R6, 2026-12-02)

Absence is the state the store commands exist to change, so refusing them is a
deadlock: a fresh clone's committed `indexed.toml` names collections that clone
has never built, and `index create` — the one command that could build them — was
itself refused by the resolution that ran before its body.

The rule is one line of policy, not a second file: **the definition is a
declaration of intent, and the store's contents are its state.** Those commands
pass `strict_selection=False` to `resolve_collections_context` and
`display_storage_mode_for_command`, then print `report_selection_notices`
(`cli/utils/storage_info.py`), which emits `CliContext.warnings` plus each
`selection.unresolved` reason — `print_warning` on the console, or `typer.echo(...,
err=True)` under `--simple-output` where stdout is a parseable envelope. Nothing
records "expected absent": once `index create` lands the collection, the next
resolution finds it and reports nothing.

Two consequences worth naming:

- `index create`'s post-create notice compares against `selection.scope` (the
  *intended* names), not `selection.names` (the resolved ones). Creating a
  collection the definition already lists is exactly the bootstrap, so it is in
  scope the moment it exists.
- **A stable id is not bootstrappable, and that is deliberate.** `use` accepts an
  id or a name, and an id binds one store's registry record: `index create` has
  no id input, and a freshly created collection gets a fresh id, so no command can
  make an unknown id resolve. Its notice says exactly that and names the two real
  remedies (list the collection by name, or let `indexed storage migrate` write
  the id here). A definition meant to travel between machines uses names today;
  making ids portable across stores is a separate mechanism, not a second
  bootstrap channel bolted onto this one.
- `index lsp` and `index init` keep `strict=True`: neither has a per-entry notice
  channel (a language server cannot report a per-source gap, and `init` must not
  print "Setup complete" past a broken selection — #340 review). They fail
  loudly on an entry the store lacks; `index create` is what makes their next run
  succeed.


## Where the selection is applied

- `CliContext` gains `workspace: Path`, `selection: WorkspaceSelection | None`
  and `warnings: tuple[str, ...]`. The selection carries resolved
  `(id, name)` pairs plus the definition's path and root.
- `indexed search` with no `--collection` filters the store's collections by the
  selection (R1/R2 take effect here), in definition order. A selected collection
  the store no longer serves is named in the payload's `sources` (status
  `missing`), with the other selected sources still answering — see
  [project-search](../project-search/tech.md). A malformed definition raises on
  every path.
- `indexed search --collection NAME` outside the selection warns and proceeds
  (R5).
- `indexed index create` does **not** edit the definition (a committed file is
  not a command's to rewrite). The collection lands in the global store, so the
  command warns that the new collection is not yet in the repository's scope —
  unless the definition already names it, which is the bootstrap (R6).
- `KnowledgeBackend` (`indexed.lsp`) takes `selected_names` and filters
  `statuses()`, so `workspace/symbol`, hover and diagnostics see the same scope
  as the CLI.
- The MCP server resolves the definition **per request** from the client's
  declared roots — see [mcp-request-scope](../mcp-request-scope/tech.md). It uses
  this feature's discovery and resolver unchanged, and differs in two documented
  ways: a request with no definition fails closed (product R4 is CLI-only), and an
  explicit collection outside the selection is an error rather than R5's warning.
- `indexed storage migrate` writes the definition at the worktree root instead
  of the pointer, and `--rollback` removes the entry it added (deleting the file
  when that entry was the only one).

## Migration off the pointer (#346 → this feature)

`indexed storage migrate` journals the definition root (`journal["definition"]`)
beside its steps, so a resumed run selects the collection in the same file the
first attempt created, and a step is idempotent: a file that already lists the
collection's name or id stays unchanged, and the report says so. Otherwise a
`version = 1` file is rewritten whole and a `version = 2` file is edited in place
([project-init](../project-init/tech.md#scope)). Each step journals whether the
migration added the id (`added`). `--rollback` removes only an id it added (always, for
a journal without the field). An id the file listed before stays, with its registry
record. For a workspace migrated under #346, rollback also deletes the legacy pointer —
leaving it would keep routing that workspace at a store that no longer holds the
collection.

## Legacy pointer: read-only, deprecated

`.indexed/collections.json` keeps its reader and loses its writer. Reason: it
shipped with the registry and it is the *only* thing routing an already-migrated
workspace at the shared store; dropping the reader would make those collections
unreachable rather than migrated. A workspace still relying on it gets one
warning line naming `indexed.toml`, and the pointer is documented as removed in
the next minor. It is never written again.

## Module boundaries

`config/workspace_selection.py` is the `config` layer, with
`config/source_declarations.py` for `[sources]`: it reads TOML and the
registry, and imports neither `core` nor `cli`. It is consumed by
`cli/composition.py` and `cli/storage/commands/_migration.py`; nothing in
`core`/`connectors` imports it.
