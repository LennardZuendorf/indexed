---
type: feature-tech
feature: project-init
sibling: product.md
parent: ../../tech.md
updated: 2026-12-30
---

# Feature: Project Init — Tech

**Product:** [product.md](product.md) · **Plan:** [plan.md](plan.md) ·
issue [#476](https://github.com/LennardZuendorf/indexed/issues/476)

**Status:** built; see [plan.md](plan.md) for the acceptance run and open gaps.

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

- Every type except `files` also takes `refresh`, the pace of
  [background refresh](../background-refresh/tech.md#the-refresh-key). It is not a build
  option, so changing it never makes a source *changed*.

- A declared name is a valid collection name and does not look like a stable id. The form
  `text:text@text` is refused as in `use`.
- `path` is relative to the directory holding `indexed.toml`, written with `/`. It must
  resolve inside the Git root (without Git, that directory), symlinks included. An empty
  `.git` directory does not establish a Git root. Absolute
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
`UnresolvedEntry`; its remedy is `indexed init`.

Only `init` and the offer after `index create` write the file, and only to create it
([below](#the-first-file)). `storage migrate` wrote it until 2026-12-23
([decision](../../decisions/remove-migrate-commands.md)).

## `indexed init`

`cli/init_sources.py` holds comparing and reporting, `cli/init_remote.py` building the
remote types, `cli/init_definition.py` `--write-definition` and file creation,
`cli/init_setup.py` the interactive setup; `cli/init.py` stays thin.

1. Resolve the definition without failing on unbuilt entries, then prepare directories
   and the model.
2. No definition: offer to set up [the first file](#the-first-file). Unless one is written,
   finish.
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
5. Print a result per source, then warm the search worker. Exit 1 if any source failed
   or conflicted. Sources fail one at a time; a failed rebuild keeps the previous index.

`source_reader` in the core facade returns the manifest `reader` block behind the same
checks `create` runs before replacing a collection.

**Same source** treats a manifest without `includeAttachments` (older Jira and Confluence
collections) as unknown, not as changed.

**Same source** is decided from the collection manifest's `reader` block, which already
stores type, location and options. Location is the resolved path for `files`, host and
repositories for GitHub, the selection (`pages`, `databases`, `exclude` and
`database_filters`, ids normalized) for Notion, base URL for the others (Confluence Cloud
with or without `/wiki`). `index update` keeps the manifest's `reader` block, so an
updated collection still compares as *ready*.

**Checkouts.** A declared `files` source that is a folder in the definition's own Git
repository is built as a checkout-managed collection
([#494](https://github.com/LennardZuendorf/indexed/pull/494)), once the repository has a
commit. Each worktree, clone or branch then has its own version:

- No version for this checkout: *missing*; `init` adds one and leaves the others. If
  its declaration also differs from the recorded options it is *changed*, and not
  building it exits 1.
- A version whose files changed: *ready*, and `init` names `indexed index update`.
- Another repository that declares the name: *conflict*, also when it lacks the source
  folder; ownership is checked first. #494 compares remote URLs
  exactly, so an SSH and an HTTPS clone of one repository also conflict.
- A rebuild changes the collection's recorded options, then builds this checkout's
  version. A failure restores the options and keeps the old version.

Other `files` sources (no repository, no commit, a single file) are unmanaged: ready from
the same path, a conflict from any other.

**Reading from another repository.** A workspace that is not the owner (another
repository, or a folder outside Git) and does not declare the name under `[sources]` reads
it read-only (`reads_foreign`, `lease_checkout(read_foreign=True)`). It gets the build with
the newest manifest `updatedTime`, preferring checkouts not pending deletion. Stored data
is unchanged.

- `search`, `expand` and `inspect <name>` work, in CLI and MCP. `inspect` marks the version
  read `read-only`. The owner's source files are not compared first, so the version may be
  behind them.
- Git options are not applied: the result says `built-by-another-repository`, and
  `--changed-since` with that collection named is an error. No history is attached.
- History, navigation and LSP refuse it. Watching, updating and rebuilding stay with the
  owner.
- A workspace that declares the name keeps the refusal. The owner's worktrees and clones
  read only their own versions.

**Building** calls the core `create` facade with the composition wiring, not the
interactive `create` command, so nothing prompts or overwrites by accident. Cloud or
Server is detected from the URL by `create`'s own `resolve_source`. Every option that
decides what is read, and from where, is set with its default in a temporary in-memory
overlay per source, so user config and `INDEXED__*` cannot widen or redirect it, and
`config.toml` is not written:

| `type` | Overlaid |
|---|---|
| `files` | `path`, `include_patterns`, `exclude_patterns`, `respect_gitignore` |
| `github` | `repos`, `host`, `project`, `state`, `labels`, `include_pull_requests`, `graphql_url`, `modified_since` |
| `jira`, `confluence` | `url`, `query` |
| `outline` | `url` (Cloud when not declared), `collection_ids`, `modified_since` |
| `notion` | `pages`, `databases`, `exclude`, `database_filters` |

Content settings (attachments, comments, chunk size) stay the user's. `verify_ssl`
(GitHub, Outline) is overlaid with the value in the global `config.toml`, default `true`,
so neither a committed `.indexed/config.toml` nor `INDEXED__*` can turn verification off
here. A
`None` overlay replaces a stored value, but tables merge, so
`temporary_overlay(replace=...)` drops the user's `database_filters` first. The overlay
also hides the other sources' tables: `bind()` validates every registered table, and a
partial one (the email `index create` saves under `[sources.jira]`) would fail an
unrelated build.

**Credentials.** Looked up where the connector looks. A missing one fails the source and
names the variables. On a terminal the `ensure_*` prompts of `index create` run first
(GitHub has none), and a failed build restores `config.toml`. End of input at any
credential prompt, `index create` included, names the variable. A 401 or 403 adds the
variable to check.

## The first file

Where no definition applies and the resolved store is the global one, a terminal run of
`init`, or of `index create` after it succeeds, asks (default no) whether to set up
`indexed.toml`: existing collections for `use` and any number of new sources, reviewed
before one exclusive create ([init-setup](../init-setup/tech.md)). The place is the Git
root, or outside Git the current folder, never `$HOME` or above. Nothing is asked without
a terminal or under a machine output mode.

`--write-definition` asks nothing and creates this file at the Git root:

```toml
version = 2

[sources.<name>]
type = "files"
path = "."
```

The same run then builds it. `<name>` is the Git root's directory name with each run of
characters outside `A-Za-z0-9_-` turned into `-`, cut to 64 and trimmed of `-` and `_`.
Nothing left gives `repository`; the form of a stable id gets the prefix `repo-`. So the
name is a valid collection name and a bare TOML key, and needs no escaping.

- `--write-definition` creates the file without asking, also with `--simple-output`,
  without a terminal and with `--skip-sources` (which then builds nothing). Otherwise
  those three write nothing, and `--skip-sources` does not ask.
- The file is created exclusively: nothing is edited, replaced or followed.
- A definition that already applies is left alone; the flag says so.
- The flag needs a Git repository. It fails before any model download outside one, when
  the Git root is `$HOME` or above it seen from inside `$HOME` (discovery would not read
  the file), or when `indexed.toml` is something other than a file.

## Token and host trust

`indexed.toml` is committed, so its author chooses the host that gets the user's token.
`init` checks the endpoint the connector will call before any credential prompt or
request. Trusted without asking, over https on the default port:

- `github`: `github.com`, `api.github.com`, `*.ghe.com`
- `jira`, `confluence`: `*.atlassian.net`
- `outline`: `app.getoutline.com`
- `notion`: always; the API address is fixed

A rebuild of a collection that already reads from the same origin is also trusted.
Otherwise a terminal run confirms (default no) once per origin; without a terminal, or
with `--simple-output`, the source fails and names `indexed init --trust-host <host>`.
The flag repeats and takes `host[:port]` (https) or `http(s)://host[:port]`.

`config/trusted_hosts.py` stores approved origins (`scheme://host[:port]`, lowercased,
default port dropped) in `trusted_hosts.json` under `get_global_root()`, written
atomically. No workspace file, `config.toml` or environment value is read for it. A
corrupt or unreadable file trusts nothing. An approval is per origin, not per source type.
The gate covers `init` only: `index create` takes its URL from the user, and `index
update` reads the URL the collection was built with.

**Repository `.env` files** (`<workspace>/.env`, `<workspace>/.indexed/.env`) may set only
the credential variables of the supported sources, `HF_TOKEN`, and `INDEXED__*` except
`INDEXED__SOURCES__*` and `INDEXED__DEVELOPER__*`. Anything else is ignored: `HTTPS_PROXY` or a CA bundle would send
the token through a clone's own proxy, and `PATH` or `LD_PRELOAD` would run its code in a
later subprocess. Each ignored name is warned about once, without its value. The global
`~/.indexed/.env` and real environment variables are unaffected. This applies to every
command; see [.env loading](../../tech/config/config-env-loading-hierarchy.md).

**Where a definition applies**, a secret (the `init` prompt, `config set`, `index create`)
is written to the global `~/.indexed/.env`, never `<workspace>/.indexed/.env`, and that file
is read in local mode too.

**Not on a terminal** nothing prompts: no file is written without `--write-definition`, a
missing credential fails that source, a changed source is only reported. `--simple-output`
emits one JSON object with the state of every source.

**Flags:** `--skip-sources` prepares only model and directories. `--write-definition`
creates the first file. `--rebuild-changed`
replaces the confirmation, `--trust-host` approves a host. Existing flags are unchanged.

## `indexed index update`

`resolve_collections_to_update` takes every collection in the store when no name is given.
Pass it the selection from the resolved context instead, unless `--all` is set or there is
no definition. An empty result updates nothing; it never falls back to the store. The
explicit `--engine` flag is checked after that and never widens the scope. An entry in scope
that is not built is reported with `indexed init` as its remedy and does not fail the run. An
unknown collection id keeps its own remedy (list it by name). `--all` together with a name
is an error. `--simple-output` adds `missing_collections` (names) and `left_alone` (count)
when they apply. A checkout-managed collection another repository may only read is skipped
with the instruction to update it there; `--simple-output` lists it under `read_only`.
Naming it exits 1. One this workspace declares but does not own still fails. The MCP watcher
keeps its own scope rules and does not watch a read-only collection.

This changes what an existing command does, so it goes in the release notes.

## Constraints

- `indexed init --help` and startup stay under one second: import connectors and engine
  inside the build step.
- Building writes aside and swaps, as `create` does, so a failed rebuild keeps the old index.
- Two `init` runs at once: `create` holds the per-collection lock in
  `core/collection_guard.py`, so the second waits. It re-checks a source right before
  building it.
- `index create` still never edits `indexed.toml`.
