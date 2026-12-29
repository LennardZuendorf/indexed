# The `indexed.toml` file

A committed `indexed.toml` at the root of a repository decides which collections the CLI, the
MCP server and the editor search there. `version = 2` can also declare how to build them.

Without a file, the CLI, the MCP server and the editor search every collection in
`~/.indexed`.

`indexed init --write-definition` writes the first one with the repository's own files as a
source, and builds it. It needs a Git repository and never edits an existing file.
Collection names are shared by every project on the machine, so keep them specific.

On a terminal where no `indexed.toml` applies, plain `indexed init` offers to set one up
instead (default no): pick existing collections, add new sources, review the file, then it
builds them. `indexed index create` makes the same offer afterwards, with the new
collection preselected (not with `--local`). Both also work outside Git, never in your home
folder or above, and neither asks without a terminal, in CI or in a machine output mode.

## Add issues and a wiki

Declare them next to the code and run `indexed init`. It builds only what is missing:

```toml
[sources.acme-issues]
type = "github"
repos = ["acme/api", "acme/web"]

[sources.acme-wiki]
type = "confluence"
url = "https://acme.atlassian.net/wiki"
query = "space = ENG"
```

Credentials come from the environment or `.env`, never from `indexed.toml`. The variable
names are in [Sources](sources.md#credentials).

`indexed init` flags for this:

| Flag | Effect |
|---|---|
| `--trust-host <host>` | Let declared sources send your token to a self-hosted or Enterprise host (repeatable) |
| `--skip-sources` | Prepare the model and directories only, and ask nothing |
| `--rebuild-changed` | Rebuild sources whose declaration changed, without asking |

Refresh from inside the repository after a commit, checkout or pull, or when files
or remote content change. A search of your own code reports it as stale until you do:

```bash
indexed index update          # the collections indexed.toml declares or uses
indexed index update --all    # the whole store
```

## Use another repository's collections

Each repository declares only its own sources. To search what another one builds, run
`indexed init` there once, then list the names here:

```toml
version = 2

[sources.acme-web]
type = "files"
path = "."

[collections]
use = ["acme-api", "acme-issues"]
```

A collection built from another repository's folders is read-only here: you search what its
owner built last, and only the owner updates it (`update --all` skips it too).

## Sharing collections between workspaces

All projects of one user share the store at `~/.indexed/data/`. To use a collection in
several repositories, build it there once, without `--local`:

```bash
indexed index create files --collection indexed-docs --path ./docs
```

Then list its name in a committed **`indexed.toml` at the root of each repository**. The
other repositories read that index instead of rebuilding it. The file is the repository's
scope, and it is what travels between clones. A `files` collection built from a
repository's own folder can also be versioned per checkout (a declared source always is,
once the repository has a commit): each of that repository's worktrees and clones then
builds its own version with `indexed init`, and other repositories read the owner's latest
one, read-only.

```toml
# indexed.toml — commit this file.
version = 1

[collections]
use = ["indexed-docs"]
```

Entries are collection names. Stable ids that an earlier release wrote still resolve on
the machine that has them. Both resolve against `~/.indexed/data/`, so nothing is copied
into the repository. A collection in a project's own `./.indexed` is not shared: build it
again in the shared store. With the file in place `indexed index search` searches **only** the listed or
declared collections, and `indexed lsp` scopes `workspace/symbol`, hover and diagnostics
the same way; `-c NAME` (repeatable) still searches outside them, with one
warning line per outside name. Without the file every collection in the store is
in scope, over MCP too.

The file is a **declaration**, not a lock: it says what the repository will
search, and the store says what exists today. So a fresh clone is not deadlocked
by it — on a machine where the store does not hold the listed collections yet,
`indexed init` builds the declared ones, `indexed index create <source> --collection <name>`
builds any one you name, `indexed index update` refreshes the ones in scope that exist, and
`indexed index inspect` lists what the store serves. Each of them prints one line for an entry the store
cannot serve yet, naming the entry and the remedy, so the narrower scope is never
silent. A malformed file or an unsupported `version` is still fatal on every
command: tolerance is about the store's contents, never about a file that cannot
be read. `index search` answers from the entries that resolve and names a dead
one per source in the payload (`sources[].status = "missing"`, with the file and
the remedy); `indexed init` builds it or names it, and `indexed lsp` fails loudly, because
it cannot report a per-entry gap. `index create` never edits an existing file: a
collection created in a repo with a definition warns that it is outside the scope
until you list it — unless the definition already names it, which is exactly the
bootstrap. Names are what travel: a stable id binds one machine's registry
record, so a definition meant for other clones lists names (`use` accepts both).

## Declaring sources (`version = 2`)

A `version = 2` file can also say how the repository's own collections are built. Each
`[sources.<name>]` table declares one, and the table name is the collection name:

```toml
version = 2

[sources.acme-api]
type = "files"
path = "."
exclude = ["dist/.*"]

[sources.acme-wiki]
type = "confluence"
url = "https://acme.atlassian.net/wiki"
query = "space = ENG"

[collections]
use = ["acme-web"]   # built elsewhere
```

| `type` | Required | Optional |
|---|---|---|
| `files` | `path` | `include`, `exclude`, `respect_gitignore` |
| `github` (issues only) | `repos` (list of `owner/name`) | `url` (Enterprise host) |
| `jira`, `confluence` | `url`, `query` | |
| `outline` | | `url` |
| `notion` | | `pages`, `databases`, `exclude`, `database_filters` |
| `slack` | `channels` (names or IDs) | `max_age_days`, `max_threads`, `include_files` |

Every type except `files` and `slack` also takes `refresh`: `"30m"`, `"6h"`, `"1d"` or `"off"`, at least
five minutes. It sets how often an MCP server refreshes that collection, or stops it from doing
so. It never turns refreshing on: that is `refresh_enabled = true` under `[mcp]` in your own
`~/.indexed/config.toml`. Without `refresh` the server uses `[mcp] refresh_interval` (one hour).

A declared collection is in scope without being listed under `use`, and `use` is optional.
`indexed init` builds every declared source that is missing. In a Git repository,
each worktree, clone or branch gets its own version of a folder source. Running it again
leaves what is built alone; a source whose declaration changed is rebuilt only after you
confirm, or with `--rebuild-changed`. `--skip-sources` prepares the model and directories
only. A source that fails does not stop the others, and `init` then exits 1. A name that
already belongs to a collection built from a different source is an error, and nothing is
overwritten.

Remote sources read their credentials from the environment or `.env`. The file is
committed, so it chooses the host that receives your token: for a host that is not
github.com, `*.ghe.com`, `*.atlassian.net` or app.getoutline.com, `init` asks once
(Notion's and Slack's addresses are fixed). Without a terminal, approve it with
`indexed init --trust-host <host>`.

`path` in the file is relative to the folder holding `indexed.toml`.

The file is refused when it has:

- an unknown key anywhere;
- a credential such as `token` or `password` (the error names the variable to set, or says
  to remove the key when none applies to that `type`);
- a `url` that is not `http(s)://host[:port][/path]` with a valid host and port, or that
  contains `@`, `?` or `#`;
- a `path` that is absolute, starts with `~`, uses a backslash, or leaves the repository;
- `refresh` under five minutes, or on a `files` source (watching keeps those current);
- a name under both `[sources]` and `use`;
- a `use` entry that is not a collection name or stable id (a path or URL);
- a `use` entry or `[sources]` name of the form `user:password@host`.

Releases without `version = 2` support refuse the whole file and name the version.

The older `./.indexed/collections.json` pointer is deprecated and read-only; it
keeps working with one warning naming `indexed.toml`.
