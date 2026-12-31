# Command line

The commands by task. `indexed <command> --help` lists every option, and
[indexed.sh/docs](https://indexed.sh/docs) has the configuration guide.

```bash
# Setup
indexed init                              # model + data dirs; builds what indexed.toml declares (or offers one)

# Create collections (Jira/Confluence auto-detect Cloud vs Server from --url)
indexed index create files --collection my-project --path ./src
indexed index create files --collection notes --path ./NOTES.md   # one file: its folder is the base
indexed index create jira --collection jira-issues --url https://your-domain.atlassian.net
indexed index create confluence --collection wiki --url https://your-domain.atlassian.net/wiki
indexed index create outline --collection docs
indexed index create notion --collection notes   # needs NOTION_TOKEN
indexed index create slack --collection chat --channel general   # needs SLACK_TOKEN
indexed index create github --collection my-repo --repo owner/repo   # issues; --include-pull-requests adds PRs

# Search
indexed index search "authentication flow"
indexed index search "bug reports" --collection jira-issues
indexed index search "bug reports" -c jira-issues -c wiki  # exactly these
indexed index search "why was this refactored" --rerank
indexed index search "authentication flow" --json        # indexed.search/1 payload
indexed index search "recent work" --changed-since HEAD~5  # files collections
indexed index search "who wrote this" --git-provenance
indexed index search "who wrote these lines" --git-line-blame
indexed index search "what changed lately" --git-rerank
indexed index search "auth" --freshness                    # warn if the index is behind
indexed index expand "<ref>"                             # a hit with its neighbouring chunks
indexed index search "authentication flow" -i            # browse the hits
# A filter a collection cannot honour warns per collection, never silently

# Follow recorded links (see knowledge-graph.md)
# For trail, enable developer.history before indexing a checkout
indexed graph export --json --kind file --limit 20
indexed graph open --include src --exclude src/generated --hide-unused
indexed index links --collection app --file src/orders.py --direction in --relation imports --json
indexed index links "<returned id>" --direction out --depth 2
indexed index trail app src/orders.py:42 --json  # repository-relative, one-based
indexed index links owner/name#12             # what links to and from it

# Manage collections
indexed index inspect                    # list all collections
indexed index inspect my-project         # inspect specific collection (+ freshness)
indexed index update my-project          # update a collection
indexed index update                     # those indexed.toml selects (all without one)
indexed index update --all               # the whole store
indexed index remove my-project          # delete a collection (asks first)

# Keep a collection fresh while you work (opt-in, foreground)
indexed index watch my-project           # Ctrl-C to stop
indexed index watch my-project --debounce 5 --poll-interval 1

# Configuration
indexed config list                              # resolved configuration
indexed config set core.v2.search.max_docs 20
indexed config set core.v2.ranking.mode dense    # opt in to cosine-only ranking

# Editor integration (Language Server Protocol, stdio)
indexed lsp                              # point your editor's LSP client here
```

## Search results

Each hit is named by its section, with the collection and relative path below it, an
excerpt around the query words, and the next command at the end:

```text
⌜▪⌟ "how are failed requests retried" · demo · 1 hit · 0.1s

 1  Retry policy                                                   0.68 ⣿⣿⣿⣿⣿⣀⣀⣀
    demo · retry.md
    │ Requests are retried three times with exponential backoff. A 429
    │ response resets the backoff window instead of failing the call.

Next  indexed index expand iref1.eyJjIjoiZGVtbyIsImQiOiJyZXRyeS5tZCIsImgiOiJjMDdjM2Y3YWE0ODRkYTQ1IiwibiI6MSwidiI6MX0
      -i to browse
```

Piped output, `NO_COLOR` and ASCII terminals get the same layout with ASCII characters.
`indexed index search "your query" -i` lets you pick a hit and then expand it, open it,
print its reference or search again. It needs a terminal and cannot be combined with
`--json`, `--simple-output` or `--output json`. "Open" runs `$VISUAL` or `$EDITOR` for a
local file (without one, the path is printed) and your browser for a web address.

## Bare commands

On a terminal, a command that is missing an argument asks for it:

| Command | Asks for |
|---|---|
| `indexed index create` | source, its fields, a name, then a review; prints the equivalent command |
| `indexed index search` | the query, then the collection when there is more than one |
| `indexed index remove`, `indexed index watch` | which collection |
| `indexed index expand` | a result reference |
| `indexed config get`, `indexed config set` | a key, and for `set` a value |
| `indexed install` | which agents, then a preview and a confirmation |

`indexed index update` and `indexed index inspect` still act on all collections.
Ctrl+C at a question cancels and exits 130.

## Scripts and agents

Nothing prompts without a terminal on stdin and stdout, when `CI` or `INDEXED_NO_INPUT`
is set, or in a machine output mode. The command fails and names the flag or variable
that supplies the value.

> **Breaking change:** without a terminal, `index remove` and an `index create` that
> would overwrite a collection no longer read a piped `y`. Pass `--force`:
>
> ```bash
> indexed index remove my-project --force
> indexed index create files --collection my-project --path ./src --force
> ```

For one versioned JSON shape from every command, errors included, put `--output json`
before the command or set `INDEXED_OUTPUT=json`:

```bash
indexed --output json index search "your query" -c nope
```

```json
{
  "schema": "indexed.cli/1",
  "command": "index search",
  "ok": false,
  "exit_code": 1,
  "elapsed_ms": 184,
  "version": "0.0.11",
  "store": { "mode": "global", "path": "/home/me/.indexed/data/collections", "definition": null },
  "data": null,
  "warnings": [],
  "errors": [
    { "code": "collection_not_found", "message": "Collection 'nope' not found", "hint": "indexed index inspect" }
  ]
}
```

Error codes and the `data` of each command:
[`reference/cli-output.md`](reference/cli-output.md). The `--json` and
`--simple-output` payloads and the MCP tools are unchanged; `--simple-output` still
removes a collection without `--force`.

## Without a definition file

```bash
indexed init --skip-sources                                       # fetch the model, ask nothing
indexed index create files --collection my-project --path ./src
indexed index search "your query"
indexed index search "your query" --json                          # the payload MCP tools return
```

Without an `indexed.toml`, a search covers every collection in the store. On a terminal,
`indexed init` and `indexed index create` offer to
[set one up](indexed-toml.md).

Where no `indexed.toml` applies, `--local` on `index create` keeps a collection in
`./.indexed` of the current folder instead. Search it with `indexed --local index search`.
Under an `indexed.toml`, `--local` is ignored.

## The model download

`indexed init` creates `~/.indexed`, validates your config and fetches the embedding model
`sentence-transformers/all-MiniLM-L6-v2` into the Hugging Face cache (`~/.cache/huggingface`;
`HF_HOME`, `HF_HUB_CACHE` and `XDG_CACHE_HOME` move it). It fetches only the files the embedder loads: the ONNX export it
runs by default, the safetensors weights it falls back to, the tokenizer, and the configs the
sentence-transformers modules read, about 178 MB on a clean cache. It does not fetch the
repository's other exports (OpenVINO, TF, the quantised ONNX, the torch `.bin`). It is
idempotent.

Skipping it is safe, and it defers nothing beyond that download: the first
command that embeds fetches the same ~178 MB at that moment instead, and says so. Neither path ever
pulls the whole repository. After that one download, code and text files are indexed and
searched offline (`HF_HUB_OFFLINE=1`); remote sources and
[remote backends](backends.md) still need the network. A remote embedding provider has no
local model to prepare, though the first index still fetches the default tokenizer from
Hugging Face. A cache from an older
release has no ONNX export: re-running `indexed init` fetches just that one file (90 MB) and
switches the search path over — no `--force`, no weight re-download.

Two features download further models on first use: `--rerank`
(`cross-encoder/ms-marco-MiniLM-L-6-v2`), and reading PDFs or images (the Docling models).

## Git history

Commit search covers a `files` source declared in `indexed.toml`, inside its own Git
repository. It is off by default:

```bash
indexed config set developer.history true
indexed index update
indexed index history search "retry backoff" --collection my-repo
indexed index history open "<handle>" --collection my-repo
```

It indexes up to 100 first-parent commits, 20 paths per commit and 8 KiB of diff per path.
With `developer.semantic_history` also on, `--semantic` searches blamed lines by author,
change and code.

## The search worker

Searches share one background process, so a warm model serves the CLI, MCP and the editor.
`indexed runtime status` shows it, `indexed runtime stop` ends it, and the next search can
start it again. Turn it off with `indexed config set runtime.enabled false`.

## Collections from the v1 engine

Indexed creates and searches v2 collections with hybrid ranking by default.
Set `core.v2.ranking.mode` to `dense` for cosine-only ranking or `hybrid` to
restore the default. Old v1 selectors in config and environment give
guidance. Equivalent search settings under `core.v1.search` still resolve.
Move those settings to `core.v2.search`. Set the v2 cosine threshold separately
if you used the old squared-L2 threshold.

A v1 collection cannot be searched, updated or converted; build it again from its
source. `indexed index inspect NAME` prints the two steps: move the old directory
out of the store, then run `indexed index create <source> --collection NAME`. The
source must still be available, because the old index is not read.

A collection that an earlier release upgraded keeps working. If its source could not
be verified at the time, it is a snapshot: search and expand work, update and watch
refuse, and you rebuild it under a new name. A `NAME.v1-backup` directory or an entry
under `.indexed-migrations/` left by an upgrade is never listed or deleted. When a
command refuses because of one, move it out of the store and retry.

## What an update deletes

`indexed index update`, manual or by the server, makes a remote collection mirror its source.
Except for Slack (below), it reads only new or changed documents, re-embeds only changed text, and **removes** documents
that are deleted, archived or no longer match the query, selection or filters the collection
was created with (a query like `updated >= -30d` therefore drops issues as they age out).

Slack differs: every listed channel is read again, and whatever that read no longer returns is
removed — nothing in that read is confirmed with the source, so it gets the two refusals below
that measure the read itself (the source returning nothing, and more than half of 20 or more
documents going). A failed read changes nothing.

For the other remote sources, each document is first confirmed with the source, and anything inconclusive is kept. A failed
listing or an unverified login deletes nothing. The update is refused, and the index kept, when:

- the source lists nothing;
- a configured repository or Outline collection has disappeared;
- a project or space holding 20 or more documents disappears;
- more than half of 20 or more documents would go.

If you meant it, run `indexed index update <name> --allow-deletions`. It takes one named
collection, never all of them, and the server never uses it.

On Jira Cloud and Confluence a document you lost permission to see counts as gone.
Some removals are late or never happen: a Jira Server issue that only left the query, and a
Confluence page that answers "not found", go on a later update at least an hour after the
first; an Outline document your token may not read (trashed, seen by a read-only token) stays.

## Upgrading to partial sync

These change for existing remote collections:

- **The first manual `indexed index update` fetches the whole source again.** Vectors of
  unchanged text are reused, except for path-prefixed chunks in collections created by a
  0.0.x release. The server does not refresh a collection before that update.
- **Updates now delete documents** ([what an update deletes](#what-an-update-deletes)).
- **Updates reuse the settings the collection was created with** (query, selection, filters,
  attachment settings where stored). Changing config or environment no longer changes them;
  create the collection again. Older collections did not store every setting and still take
  the missing ones from your config.
- **Outline:** the API key needs the `auth.info` scope (`auth:read`), and `attachments:read`
  for attachments. A global `read` scope covers both.
- **Confluence Cloud:** reads comments with CQL search and attachments with the v2 API; a
  scoped token needs the v2 read scopes for pages, comments and attachments.
- **Notion:** a database query cut off at Notion's result limit now fails the update; narrow
  it with `database_filters` and create the collection again.
- **Jira:** a redirecting URL is refused; create the collection with the final URL.
- **Python 3.14** is required.

### Not yet checked against live services

Partial sync and refresh are tested against mocked APIs only. Check these before you rely on
unattended refresh:

- **Jira:** whether editing or deleting a comment or attachment changes the issue's `updated`
  time; Server/Data Center with a bad token or an issue you may not see.
- **Confluence:** Cloud and Server behaviour as a whole, in particular Cloud comment search,
  attachment downloads and deleted pages.
- **Outline:** whether renames, moves and attachment changes move `updatedAt`; older
  self-hosted releases.
- **GitHub:** deleted, transferred and redacted items, large project boards, GHES.
- **Notion:** the whole connector.

## Watching a collection

`indexed index watch <collection>` (or `-c/--collection`) first runs an incremental update
to catch up, then polls the source directory and updates once a burst of edits goes quiet,
so edits, new files and deletions show up in search without a manual `index update`. It
only works for `files` collections (remote sources have no local change signal) — any
other source type is refused with **exit 2** — and it is **opt-in**: nothing starts it
except typing the command, it runs in the foreground, and Ctrl-C is the off switch. `--once` runs a single update pass and exits instead
of watching.

While it runs it prints one line per update it applies (`updated collection from N
watched file(s)`) and one line when it picks up again after the source path went away —
at the default log level, so an edit landing is visible without `-v`.

If the watched directory disappears (unmounted drive, renamed folder), the watcher logs
an error and **keeps the last good index** instead of updating against an empty tree; it
resumes when the path returns. Three consecutive failed updates end the command with a
non-zero exit code. If the source path is already missing when the command starts,
it refuses up front with **exit 2** — updating against an unreachable source would
empty the collection. A directory that exists but cannot be read is not caught by
that check: the first update pass fails (`Permission denied`, non-zero exit) and
the last good index is kept.

A collection tied to a Git checkout, such as a declared `files` source, can be watched only
in the repository that built it, and only while its `indexed.toml` selects it.

Tune the cadence with `--debounce` / `--poll-interval` (seconds; both default to 2.0, but a
collection tied to a Git checkout waits 5.0 seconds of quiet), or in config:

```toml
[watch]
debounce_seconds = 2.0
poll_interval_seconds = 2.0
```

Serving the same collections to a long-lived MCP server, where a per-collection command has
nowhere to run? The server takes the same watcher behind an opt-in `[mcp]` switch — see
[Keeping an MCP server fresh](mcp-server.md#keeping-an-mcp-server-fresh) for the keys, the startup-scope
rule and its cost.
