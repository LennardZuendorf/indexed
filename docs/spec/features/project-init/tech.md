---
type: feature-tech
feature: project-init
sibling: product.md
parent: ../../tech.md
updated: 2026-12-23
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

- A declared name is a valid collection name and does not look like a stable id. The form
  `text:text@text` is refused as in `use`.
- `path` is relative to the directory holding `indexed.toml`, written with `/`. It must
  resolve inside the Git root (without Git, that directory), symlinks included. Absolute
  paths, `~` and backslashes are refused. It need not exist.
- `url` is `http(s)://host[:port][/path]`. `@`, `?` and `#` are refused. The host is a DNS
  name, an IPv4 address or an IPv6 address in brackets; the port is 1 to 65535.
- A credential key is checked first and refused with the variables to set instead.
- A `use` entry with control characters is refused, and so is a file with a lone carriage
  return.
- No `version = 2` message prints a value from the file, except collection names and ids, a
  whole-number `version` and unknown key names.

The key table lives in `config`, which imports no connector; a test holds it to the
connector config schemas. The config layer returns declarations as data, with options as
written in the file. Cloud or Server detection from the URL belongs to building.

## Scope

`load_selection` puts declared names first, in file order, then `use`. Everything
downstream (CLI, MCP request scope, LSP) keeps reading `WorkspaceSelection`, so nothing
else learns about sources. A declared collection that is not built yet is an
`UnresolvedEntry` whose remedy is, for now, `indexed index create <type> --collection
<name>`; slice 2 restores `indexed init`.

`storage migrate` writes the file (`add_collection`, `remove_collection`):

- In a `version = 2` file only `[collections].use` is edited, with `tomlkit`. Sources,
  comments, data and line endings survive; a trailing comma may change.
- If the file already declares the name, or lists the name or id, nothing is added and the
  report says so. Rollback removes only what the migration added. Both hold for
  `version = 1` too. Removing the only `use` entry of a file without sources deletes the
  file.
- With `--on-collision rename` the name is the new one, so the id is added even if the
  file lists or declares the old name
  ([collection-registry](../collection-registry/tech.md)).
- The file is validated before the journal is written, dry run included, and before a
  rollback starts.
- An edit that would not parse to the intended data is not written; the error says what to
  change by hand.
- An edited `version = 1` file is rewritten whole, as before.

## `indexed init`

A new service module next to `cli/init.py` holds the logic; the command stays thin.

1. Prepare directories and the model, as today.
2. Find the definition. None: inside a Git repository on a terminal, offer to write one
   with a `files` source named after the repository. Otherwise finish as today.
3. Compare each declared source with the store and give it one state:

| State | Condition | Action |
|---|---|---|
| missing | no collection of that name | build |
| ready | collection exists, same source | leave alone |
| changed | same type and location, other options | report; rebuild on confirmation or flag |
| conflict | same name, different source | error for this source, touch nothing |

4. Print the list, then build one source at a time through the `create` path.
5. Print a result per source. Exit 1 if any failed or conflicted.

**Same source** is decided from the collection manifest's `reader` block, which already
stores type, location and options. Location is the resolved path for `files`, host and
repositories for GitHub, base URL for the others.

Two clones or worktrees of one repository are the same source, not a conflict. If the paths
differ, compare the Git remote and the path inside the repository; a match is *ready*, and
`init` names the checkout the index was built from. If that checkout is gone, offer to
rebuild from this one. Without a remote on both sides it stays a conflict.

**Building** reuses `execute_create_command`. It currently calls `typer.Exit` on failure and
prompts for missing fields, so the body needs an inner function that returns a result and
never overwrites. One source's failure must not stop the loop or leave its overlay or
prompted values for the next one; the existing overlay reset and config snapshot cover this
per run and have to run per source.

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
