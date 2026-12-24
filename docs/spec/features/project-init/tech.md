---
type: feature-tech
feature: project-init
sibling: product.md
parent: ../../tech.md
updated: 2026-12-24
---

# Feature: Project Init — Tech

**Product:** [product.md](product.md) · **Plan:** [plan.md](plan.md) ·
issue [#476](https://github.com/LennardZuendorf/indexed/issues/476)

## The file

`config/workspace_selection.py` reads both versions;
`config/source_declarations.py` validates `[sources]`.

- `version = 1`: unchanged. `[collections] use` is required and unknown keys are ignored.
- `version = 2` (the integer, not `2.0`): `[sources.<name>]` tables, `[collections] use`, or
  both. At least one entry in total. A name in both places is an error. An unknown key
  anywhere in the file is an error: `[source.x]` would otherwise narrow the scope silently.
  A `use` entry must be a valid collection name or a stable id, and must not have the
  form `text:text@text`, which can hold a password. `index create` still accepts such a
  name; list that collection by id.

| `type` | Required | Optional |
|---|---|---|
| `files` | `path` | `include`, `exclude`, `respect_gitignore` |
| `github` | `repos` (`owner/name` list) | `url` (Enterprise host) |
| `jira`, `confluence` | `url`, `query` | |
| `outline` | | `url` |
| `notion` | | `pages`, `databases`, `exclude` (lists), `database_filters` (table of tables) |

- A declared name is a valid collection name and does not look like a stable id. The form
  `text:text@text` is refused as in `use`.
- `path` is relative to the directory holding `indexed.toml`, written with `/`. It must
  resolve inside the Git root (without Git, that directory), symlinks included. Absolute
  paths, `~` and backslashes are refused. It need not exist.
- `url` is `http(s)://host[:port][/path]`. `@`, `?` and `#` are refused. The host is a DNS
  name, an IPv4 address or an IPv6 address in brackets; the port is 1 to 65535.
- A credential key is checked first and refused with the variables to set instead.
- A `use` entry with control characters is refused.
- No `version = 2` message prints a value from the file, except collection names and ids, a
  whole-number `version` and unknown key names.

The key table lives in `config`, which imports no connector; a test holds it to the
connector config schemas. The config layer returns declarations as data, with options as
written in the file. Cloud or Server detection from the URL belongs to building.

## Scope

`load_selection` puts declared names first, in file order, then `use`. Everything
downstream (CLI, MCP request scope, LSP) keeps reading `WorkspaceSelection`, so nothing
else learns about sources. A declared collection that is not built yet is an
`UnresolvedEntry`. Its remedy is `indexed init` for a `files` source and `indexed index
create <type> --collection <name>` for a type `init` does not build yet.

No command writes the file. `storage migrate` did until 2026-12-23
([decision](../../decisions/remove-migrate-commands.md)); slice 4 lets `init` create it.

## `indexed init`

`cli/init_sources.py` holds the logic; `cli/init.py` stays thin.

1. Resolve the definition without failing on unbuilt entries, then prepare directories
   and the model.
2. No definition: finish. Slice 4 adds the offer to write one with a `files` source named
   after the repository.
3. Name every missing `use` entry. Compare each declared source with the store:

| State | Condition | Action |
|---|---|---|
| missing | no collection of that name | build |
| ready | collection exists, same source | leave alone |
| changed | same type and location, other options | rebuild on confirmation or flag |
| conflict | same name, different source | error for this source, touch nothing |
| unusable | the collection cannot be read or replaced (engine v1, stranded) | error with the reader's message |

4. Print what will be built, then build one source at a time, comparing again right before
   each build.
5. Print a result per source, then warm the search worker. Exit 1 if any source failed,
   conflicted, or has a type `init` does not build.

`source_reader` in the core facade returns the manifest `reader` block behind the same
checks `create` runs before replacing a collection.

**Same source** is decided from the collection manifest's `reader` block, which already
stores type, location and options. Location is the resolved path for `files`, host and
repositories for GitHub, the selection (`pages`, `databases`, `exclude` and
`database_filters`, ids normalized) for Notion, base URL for the others.

**Checkouts.** A declared `files` source that is a folder in the definition's own Git
repository is built as a checkout-managed collection
([#494](https://github.com/LennardZuendorf/indexed/pull/494)), once the repository has a
commit. Each worktree, clone or branch then has its own version:

- No version for this checkout: *missing*; `init` adds one and leaves the others. If
  its declaration also differs from the recorded options it is *changed*, and not
  building it exits 1.
- A version whose files changed: *ready*, and `init` names `indexed index update`.
- Another repository: *conflict*. #494 compares remote URLs exactly, so an SSH and an
  HTTPS clone of one repository also conflict.
- A rebuild changes the collection's recorded options, then builds this checkout's
  version. A failure restores the options and keeps the old version.

Other `files` sources (no repository, no commit, a single file) are unmanaged: ready from
the same path, a conflict from any other.

**Building** calls the core `create` facade with the composition wiring, not the
interactive `create` command, so nothing prompts or overwrites by accident. Every option a
declaration decides (`path`, `include`, `exclude`, `respect_gitignore`, with their
defaults) is set in a temporary in-memory overlay per source, so user config cannot change
what is built and `config.toml` is not written. Slice 3 adds credentials for remote types.

**Not on a terminal** nothing prompts: no file is written, a missing credential fails that
source, a changed source is only reported. `--simple-output` emits one JSON object with the
state of every source.

**Flags:** `--skip-sources` prepares only model and directories. `--rebuild-changed`
replaces the confirmation. Existing flags are unchanged.

## `indexed index update`

`resolve_collections_to_update` takes every collection in the store when no name is given.
Pass it the selection from the resolved context instead, unless `--all` is set or there is
no definition. The explicit `--engine` filter applies after that. An entry in scope that is
not built is reported with `indexed init` as its remedy and does not fail the run. `--all`
together with a name is an error. The MCP watcher keeps its own scope rules.

This changes what an existing command does, so it goes in the release notes.

## Constraints

- `indexed init --help` and startup stay under one second: import connectors and engine
  inside the build step.
- Building writes aside and swaps, as `create` does, so a failed rebuild keeps the old index.
- Two `init` runs at once: the store has no cross-process lock for `create` today. The
  second run re-checks a source right before building it. Full locking is
  [open question 3](../../questions/open-technical-questions.md).
- `index create` still never edits `indexed.toml`.
