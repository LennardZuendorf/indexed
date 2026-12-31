# MCP server

Indexed exposes a Model Context Protocol server for AI agent integration. To register it with an agent, see [Connect coding agents](agents.md).

## Tools and resources

| Tool | What it does |
| --- | --- |
| `search` | Search every collection the repository selects, or the whole store without an `indexed.toml` |
| `search_collection` | Search one collection |
| `expand` | Return a hit with its neighbouring chunks |
| `navigate` | Follow definitions, references and calls in a checkout; needs `INDEXED__DEVELOPER__PYTHON_SERVER` or `INDEXED__DEVELOPER__TYPESCRIPT_SERVER` (absolute path to the language server, set in the server's environment) |
| `search_history` | Find commits by message, author, path or diff; needs [`developer.history`](cli.md#git-history) |
| `open_history` | Open the diff or lines behind a `search_history` handle |
| `trail` | Explain a line: its commit, pull request and issue; see [Knowledge graph](knowledge-graph.md) |
| `links` | Discover a scoped graph or follow links from a node or file |

The resources are `resource://collections`, `resource://collections/status` and
`resource://collection/{name}`. The payloads are described in
[Search result reference](reference/search-output.md) and
[Expand a hit into context](reference/expand-output.md).

## Follow recorded links

Pass `overview=true` to discover files. Take a key from the returned `nodes`
map to find importers, then use a repository-relative line to inspect history.
For `trail`, enable `developer.history` before indexing a managed checkout.

```text
links(overview=true, filters={kinds:["file"]}, limit=20)
links(node="<returned id>", direction="in", relations=["imports"])
trail(collection="app", target="src/orders.py:42")
```

You can also seed a walk with `collection="app", file="src/orders.py"`, where
the path is relative to that collection. A walk returns `indexed.links/1` for
`depth` 1 to 3 and `direction` of `in`, `out` or `both` (default). Omit the
seed, depth and direction for an `indexed.overview/1` snapshot. Both modes
default to 100 nodes. The maximum is 100 for walks and 3,000 for overviews.

Use `relations` for edge keys and `filters` for arrays of `collections`,
`source_types`, `kinds`, `groups`, `include` and `exclude`. For example, these
arguments match the [filtered CLI snapshot](knowledge-graph.md#browse-the-active-collections).

```json
{
  "overview": true, "relations": ["imports"], "limit": 80,
  "filters": {
    "include": ["src"], "exclude": ["src/generated"], "path_regex": "\\.py$",
    "source_types": ["files"], "hide_unused": true
  }
}
```

## Repository scope (MCP roots, env, or flag)

One server can serve several agents at once, so **scope is per request**: the
committed `indexed.toml` that names this request's repository, read from the
first source that can name one:

1. `indexed mcp run --workspace <path>` — explicit, process-wide. If the folder has no
   `indexed.toml`, a client root that has one still applies.
2. MCP **roots** (`roots/list`) — the per-request source, winning whenever the
   client answers. A client that advertises roots but never answers is waited
   for 0.75 s and then treated as silent, so a tool call never hangs.
3. `INDEXED_WORKSPACE` in the server's environment. `indexed install <host>`
   writes this into the entry it creates, as the default for a client that
   does not answer roots — a roots-capable client in another repository still
   gets its own scope.
4. The nearest `indexed.toml` at or above the server's working directory, unless it belongs
   to indexed's own installation or a plugin bundle.
5. Otherwise the whole global store (`~/.indexed`), and the search result says
   so in [`scope`](reference/search-output.md#scope--no-indexedtoml-applied).

A `--workspace` directory without an `indexed.toml` never widens past a client's own
file; with no such file it means the whole global store. An `INDEXED_WORKSPACE`
directory without one means the whole global store. Two clients
in two repositories with definitions still get two different answers. Without a
definition, a client can read every collection in the store, including other
projects'.

Every tool also takes an optional `workspace`: the absolute directory of one of the
client's `indexed.toml` files. It picks between several and cannot override `--workspace`.

A request that cannot be placed safely is an error that says why:

| Error `type` | Meaning |
| --- | --- |
| `NoRequestScopeError` | a configured path is not a directory; a client root does not exist; the client advertises roots, did not answer and no other source names a definition; or a tool's `workspace` argument matches none; or an `indexed.toml` is a directory or broken link |
| `AmbiguousRequestScopeError` | the presented roots resolve to more than one `indexed.toml` |
| `CollectionOutsideScopeError` | a collection named in a call is outside the definition's selection |

A malformed or unreadable `indexed.toml` or an unsupported `version` is an error too
(`WorkspaceSelectionError`). To limit a repository's searches, commit a
definition at its root (`indexed init` sets one up):

```toml
version = 1

[collections]
use = ["my-docs"]
```

A client with no MCP roots is scoped to a repository by the server's setup:

```bash
indexed install hermes                      # writes INDEXED_WORKSPACE = this repo
indexed mcp run --workspace ~/src/my-repo   # hand-written configs
```

## Server mode

The default transport is stdio. `--transport` also takes `http`, `sse` and `streamable-http`:

```bash
indexed mcp run --transport http --port 8000
```

It binds to `localhost` unless you pass `--host`. The server has no authentication, so
anyone who can reach the port can search the collections in scope.

## Keeping an MCP server fresh

An MCP server is long-lived, so there is no per-collection command to run. Turn the
[`index watch`](cli.md#watching-a-collection) watcher on for the server with an opt-in switch
(**off by default** — nothing changes if you don't set it):

```toml
[mcp]
watch_enabled = true
watch_debounce_seconds = 2.0
watch_poll_interval_seconds = 2.0
```

With it on, `indexed mcp run` plans a watcher for **every `localFiles` collection that exists
at startup**, except those tied to a Git checkout (see below): an edit, new file or deletion shows up in `search` within roughly one poll
(`watch_poll_interval_seconds`), one quiet period (`watch_debounce_seconds`) and the update
pass itself — with no manual `index update` and no server restart. A startup catch-up pass
also indexes edits made while the collection was not watched.

The watched set is fixed at startup: a collection created *while the server is running* is
not watched, and is picked up on the next restart — the set is never re-planned behind you.
Remote collections (Jira, Confluence, Outline, Notion, GitHub, Slack) are never watched: only local files
have a change signal. All but Slack are [refreshed on a timer](#refreshing-remote-sources) instead.

Collections tied to a Git checkout, such as the `files` sources declared in `indexed.toml`,
follow the connected clients instead. The server watches the ones their repositories select,
picks up a changed selection while it runs, and waits for 5 quiet seconds unless you set
`watch_debounce_seconds`. It never updates a collection that another repository built.

The cost for the startup set is one background thread per watched collection, held for the lifetime of the
server. Those threads come from the event loop's default pool, which is capped at
`min(32, CPU count + 4)`: collections past that cap wait without refreshing instead of
starting. A watcher that fails three update passes in a row also stops for that collection —
the server keeps serving the last good index, and only a restart starts it again. Same
caveats as the CLI: the server is a single writer per collection, and a source directory that
disappears keeps the last good index rather than emptying the collection.

## Refreshing remote sources

A running MCP server can keep Jira, Confluence, Outline, Notion and GitHub collections
current. It is **off by default**, because a refresh spends your token and API quota. Turn it
on in the **global** `~/.indexed/config.toml`:

```toml
[mcp]
refresh_enabled = true
refresh_interval = "1h"   # default; "30m", "6h", "1d"; at least 5m
```

or in the server's own environment with `INDEXED__MCP__REFRESH_ENABLED=true` (and
`INDEXED__MCP__REFRESH_INTERVAL`). Nothing else turns it on: a repository's
`.indexed/config.toml`, `.env` or `indexed.toml` is ignored for these two keys. In local
storage mode (`--local`, or inside a project that has its own `./.indexed/`)
`indexed config set` writes the local file, which is ignored here; edit the global file.

- **What is refreshed.** Every remote collection that the `indexed.toml` of a repository the
  server has served declares or lists under `use`. A server that has seen no `indexed.toml`
  refreshes nothing. A repository can set the pace of a source it declares with
  `refresh = "30m"` or `"off"` ([`version = 2`](indexed-toml.md#declaring-sources-version--2)); if several ask
  for different intervals, the shortest wins.
- **First run `indexed index update <name>` once** for each remote collection built by an
  earlier release. The server skips it until then.
- **Credentials and settings.** The token must be in the server's environment or in
  `~/.indexed/.env` (a connector credential from a repository `.env` also works). Proxy and CA
  variables from a repository `.env` are not passed on. Connector settings come from the
  collection itself and your global config.
- **How it runs.** One refresh at a time, in a separate process, with a 30-minute limit. Several
  servers and the CLI share one store safely: one of them fetches. Search does not wait for it.
- **Failures** keep the previous index and are retried with a growing delay, up to 24 hours.
  `indexed index inspect <name>` and the `resource://collection/<name>` MCP resource show the
  error. Every search result and `expand` result carries `refreshed_at`, refreshing on or off.
- **Not refreshed:** local folders (use `watch_enabled`), per-checkout collections, and a
  Confluence collection that does not record its attachment setting (create it again).
- **Windows:** off.
