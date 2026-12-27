# MCP server

Indexed exposes a Model Context Protocol server for AI agent integration. To register it with an agent, see [Connect coding agents](agents.md).

## Tools and resources

| Tool | What it does |
| --- | --- |
| `search` | Search every collection the repository selects |
| `search_collection` | Search one collection |
| `expand` | Return a hit with its neighbouring chunks |
| `navigate` | Follow definitions, references and calls in a checkout; needs `INDEXED__DEVELOPER__PYTHON_SERVER` or `INDEXED__DEVELOPER__TYPESCRIPT_SERVER` (absolute path to the language server, set in the server's environment) |
| `search_history` | Find commits by message, author, path or diff; needs [`developer.history`](cli.md#git-history) |
| `open_history` | Open the diff or lines behind a `search_history` handle |

The resources are `resource://collections`, `resource://collections/status` and
`resource://collection/{name}`. The payloads are described in
[Search result reference](reference/search-output.md) and
[Expand a hit into context](reference/expand-output.md).

## Repository scope (MCP roots, env, or flag)

One server can serve several agents at once, so **scope is per request**: the
committed `indexed.toml` that names this request's repository, read from the
first source that can name one:

1. `indexed mcp run --workspace <path>` — explicit, process-wide.
2. MCP **roots** (`roots/list`) — the per-request source, winning whenever the
   client answers. A client that advertises roots but never answers is waited
   for 0.75 s and then treated as silent, so a tool call never hangs.
3. `INDEXED_WORKSPACE` in the server's environment. `indexed install <host>`
   writes this into the entry it creates, as the default for a client that
   does not answer roots — a roots-capable client in another repository still
   gets its own scope.
4. The nearest `indexed.toml` at or above the server's working directory, unless it belongs
   to indexed's own installation or a plugin bundle.
5. Otherwise a named error.

Sources 1 and 3 are authoritative once reached: a configured path that holds no
`indexed.toml` is reported as such rather than replaced by a different
repository. Two clients in two repositories still get two different, correct
answers.

Every tool also takes an optional `workspace`: the absolute directory of one of the
client's `indexed.toml` files. It picks between several and cannot override `--workspace`.

A request that cannot be placed fails closed and says why:

| Error `type` | Meaning |
| --- | --- |
| `NoRequestScopeError` | no flag, the client did not answer roots (or its roots carry no definition), no env, and no working-directory definition — or a configured path has none |
| `AmbiguousRequestScopeError` | the presented roots resolve to more than one `indexed.toml` |
| `CollectionOutsideScopeError` | a collection named in a call is outside that selection |

The remedy is a committed definition at the repository root (`indexed init
--write-definition` creates one):

```toml
version = 1

[collections]
use = ["my-docs"]
```

A client with no MCP roots works when the server is scoped explicitly:

```bash
indexed install hermes                      # writes INDEXED_WORKSPACE = this repo
indexed mcp run --workspace ~/src/my-repo   # hand-written configs
```

The error envelope names this one-line fix, instead of hanging the call.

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
Remote collections (Jira, Confluence, Outline, Notion, GitHub) are never watched: only local files
have a change signal.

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
