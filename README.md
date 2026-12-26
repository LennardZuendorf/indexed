<div align="center">

<img src="./docs/img/header.png" alt="Indexed — Context for coding agents." width="960"/>

### Context for coding agents.

[![License: Sustainable Use](https://img.shields.io/badge/License-Sustainable%20Use-blue)](#license)
[![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)](#)
[![MCP Compatible](https://img.shields.io/badge/MCP-Compatible-5A45FF)](#mcp-integration)

[![ci](https://github.com/LennardZuendorf/indexed/actions/workflows/ci.yml/badge.svg)](https://github.com/LennardZuendorf/indexed/actions/workflows/ci.yml) [![weekly](https://github.com/LennardZuendorf/indexed/actions/workflows/weekly.yml/badge.svg)](https://github.com/LennardZuendorf/indexed/actions/workflows/weekly.yml)

[Quickstart](#quick-start) · [Documentation](https://indexed.sh/docs) · [Guides](https://indexed.sh/guides)

</div>

---

A local semantic index over code, docs, issues and wikis, served to coding agents over MCP. Claude Code, Codex, OpenCode, Cursor and any MCP client search one index instead of reading files one by one.

**Key Features:**
- **Stays on your machine** — all processing and storage happens locally, no data sent to third parties
- **Hybrid search** — dense vectors fused with BM25 by default, across every collection in scope, with optional cross-encoder reranking
- **Multiple sources** — local files (25+ formats), Jira, Confluence, Outline Wiki, Notion, GitHub (issues, PRs, Projects v2), and Slack channels
- **MCP integration** — works with Claude Code, Cursor, Windsurf, Cline, and other MCP-compatible agents
- **In your editor too** — `indexed lsp` serves that same index over LSP: symbol search, hover, go to definition, references and diagnostics in VS Code, Neovim, Zed and Helix. Diagnostics say only what the index can prove — this file is in no collection, or the index holds an older version of it
- **Incremental updates** — only what changed is read and re-embedded, deletions included; an MCP server can [refresh remote sources](#refreshing-remote-sources) by itself

## Quick Start

From a clone of your repository to an agent that can search it:

```bash
# 1. Install indexed globally
uv tool install --python 3.14 indexed-sh

# 2. In your repository: write indexed.toml (if there is none) and build what it declares
cd my-repo
indexed init --write-definition
git add indexed.toml && git commit -m "add indexed.toml"
indexed index update          # the index follows the checked-out commit

# 3. Connect your coding agent (or codex, opencode, claude-desktop)
indexed install claude-code

# 4. Check from the terminal what the agent will see
indexed index search "your query"
```

Restart the agent and ask it about your code. `indexed.toml` is what
puts collections in scope for the CLI, the MCP server and the editor, and an MCP
search in a repository without one fails with `NoRequestScopeError`. `--write-definition`
needs a Git repository. It writes this and never edits an existing file (on a
terminal, plain `indexed init` offers the same, default no):

```toml
version = 2

[sources.my-repo]   # the collection name, taken from the folder name
type = "files"
path = "."
```

Collection names are shared by every project on the machine, so keep them specific.

### Add issues and a wiki

Declare them next to the code and run `indexed init` again. It builds only what is missing:

```toml
[sources.acme-issues]
type = "github"
repos = ["acme/api", "acme/web"]

[sources.acme-wiki]
type = "confluence"
url = "https://acme.atlassian.net/wiki"
query = "space = ENG"
```

Credentials come from the environment or `.env`, never from `indexed.toml`:

| Source | Variables |
|---|---|
| GitHub | `GITHUB_TOKEN` |
| Jira / Confluence Cloud | `ATLASSIAN_EMAIL`, `ATLASSIAN_TOKEN` |
| Jira Server / Data Center | `JIRA_TOKEN`, or `JIRA_LOGIN` and `JIRA_PASSWORD` |
| Confluence Server / Data Center | `CONF_TOKEN`, or `CONF_LOGIN` and `CONF_PASSWORD` |
| Outline | `OUTLINE_API_TOKEN` |
| Notion | `NOTION_TOKEN` |
| Slack | `SLACK_TOKEN` |

`indexed init` flags for this:

| Flag | Effect |
|---|---|
| `--trust-host <host>` | Let declared sources send your token to a self-hosted or Enterprise host (repeatable) |
| `--skip-sources` | Prepare the model and directories only |
| `--rebuild-changed` | Rebuild sources whose declaration changed, without asking |

Refresh from inside the repository after a commit, checkout or pull, or when files
or remote content change. A search of your own code reports it as stale until you do:

```bash
indexed index update          # the collections indexed.toml declares or uses
indexed index update --all    # the whole store
```

### Use another repository's collections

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

### Without a definition file

```bash
indexed init                                                      # fetch the model only
indexed index create files --collection my-project --path ./src
indexed index search "your query"
indexed index search "your query" --json                          # the payload MCP tools return
```

**What the first run downloads.** Indexed fetches the embedding model
`sentence-transformers/all-MiniLM-L6-v2` — about 178 MB of weights, ONNX export and tokenizer —
into the HuggingFace cache (`~/.cache/huggingface`, override with `HF_HOME`).
Skipping `indexed init` only moves that download into the first `index create`;
after that every command reads from the cache and works offline
(`HF_HUB_OFFLINE=1`).

On success, `--json` prints one object with a `schema` id, documents grouped, and
a locator per hit. Check the CLI exit code before parsing stdout; escaping errors
can print a non-JSON error panel, and exit 0 can still contain an error body.
This excerpt keeps values from a real collection; the second hit is elided,
which is why `counts.hits` says 2:

```json
{
  "schema": "indexed.search/1",
  "query": "how are failed requests retried",
  "counts": { "documents": 1, "hits": 2 },
  "collections": ["docs-quick"],
  "collection_errors": [],
  "sources": [
    {
      "collection": "docs-quick",
      "source_type": "localFiles",
      "status": "ok",
      "hits": 2
    }
  ],
  "documents": [
    {
      "collection": "docs-quick",
      "source_type": "localFiles",
      "id": "retry.md",
      "path": "/var/lib/srv/hermes/profiles/prism/cache/scratch/docs-retry-min/retry.md",
      "score_kind": "l2_squared",
      "hits": [
        {
          "relevance": 0.6003,
          "score": 0.7995,
          "locator": { "kind": "headings", "headings": ["Retry policy"] },
          "text": "Retry policy\nRequests are retried three times with exponential backoff. A 429 response resets the backoff window instead of failing the call."
        }
      ]
    }
  ]
}
```

Full field list: [`docs/reference/search-output.md`](docs/reference/search-output.md).
Every hit in that payload also carries `ref`, an opaque token for that exact
chunk. `indexed index expand "<ref>" --before 1 --after 1` (or the MCP `expand`
tool) returns the match plus a bounded window of neighbours, and refuses a
reference whose chunk no longer holds the text it was issued for — see
[`docs/reference/expand-output.md`](docs/reference/expand-output.md).

## Knowledge graph: why is this line here?

Indexed can walk from a line of code to the commit that last changed it, the pull request
that delivered that commit and the issue the pull request closes. Only recorded links are
followed, each with its proof; every missing hop is listed as a gap with its reason.
Nothing is guessed, and no model is used. (Built, not yet released.)

From the root of your Git repository:

```bash
# 1. Turn on history (off by default)
indexed config set developer.history true

# 2. Index the code, tied to the checkout
indexed index create files --collection my-code --path . --checkout-index

# 3. Index its pull requests and issues (GITHUB_TOKEN or `gh auth login`)
indexed index create github --collection my-github --repo owner/name --include-pull-requests
```

The MCP server needs a committed `indexed.toml` that lists both collections. The CLI and
editor use it too, and without one they read every collection in the store:

```toml
# indexed.toml — commit this file.
version = 1

[collections]
use = ["my-code", "my-github"]
```

Then ask:

```bash
# Which commit, pull request and issue explain line 42?
indexed index trail my-code src/app.py:42

# What links to and from an issue? Add an offline graph page.
indexed index links owner/name#12
indexed index links owner/name#12 --depth 2 --html graph.html
```

- The path is relative to the repository root and the line starts at 1. The `ref` of a
  search hit works instead of `path:line`. `--json` prints `indexed.trail/1` or
  `indexed.links/1`.
- **MCP:** the `trail(collection, target)` and `links(node)` tools return the same payloads.
- **Editor:** with `indexed lsp` ([setup](#editor-setup-lsp)), hover over a line to read
  "This line". In clients that can open a document, the code action **indexed: open graph
  for this line** shows the trail as a graph page.
- After new commits run `indexed index update my-code`; refresh `my-github` the same way.

A `mentions` link only says that a text writes that reference. It can mean a number of
another repository, so read the quote.

## Why Indexed?

AI agents search your codebase on demand with grep — fast for small repos, but expensive on large ones. Every file read costs tokens. Every broad search burns context window.

Indexed pre-computes a semantic search index over your code, docs, and project tools, then exposes it via MCP. The result: relevant context on the first read, without the token overhead.

- **Not just search.** A single index over one source is the easy part — every retrieval toolkit does that. The hard, useful part is that no single source has the answer: code doesn't explain *why*, a ticket doesn't show *what shipped*, history doesn't say *if it's still true*. Indexed's direction is one merged knowledge base per project — code, docs, issues, and wikis tied together, not five indexes you query separately. See [`docs/spec/concepts/vision.md`](docs/spec/concepts/vision.md) for where this is headed (structural graph relationships, graph-aware retrieval, optional local-model-driven merging).
- **Not just code.** Index Markdown, PDFs, DOCX, PPTX, images, and 25+ formats via Docling. AST-aware code chunking via tree-sitter.
- **Not just local files.** Native Jira, Confluence, Outline Wiki, Notion, GitHub, and Slack connectors pull tickets, pages, issues, PRs, and channel messages into your index.
- **Not cloud-dependent.** Runs entirely on your machine with local embedding models and LlamaIndex-managed vector storage. No API keys required.
- **Not one-shot.** Incremental updates via `indexed index update` keep your index fresh as your sources evolve.

## Connect every agent at once

```bash
indexed install              # every agent found on this machine
indexed install --dry-run    # show each file that would change
indexed install --remove     # take it all out again
```

Each agent gets the MCP server, the `index-use`, `index-create` and
`index-update` skills, and a short nudge at session start that stays silent
until something is indexed and an `indexed.toml` sits at or above the project
(or in the workspace pinned at install). Claude Desktop gets the server only. Codex, Hermes
and OpenClaw run a hook only after you approve it: the install tells you how, or
pass `--approve-hooks` to approve the indexed hooks for you. Name one agent instead with
`indexed install <host>` (`indexed install --help` lists them).

## MCP Integration

Indexed exposes a Model Context Protocol server for AI agent integration.

### Repository scope (MCP roots, env, or flag)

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
4. The nearest `indexed.toml` at or above the server's working directory.
5. Otherwise a named error.

Sources 1 and 3 are authoritative once reached: a configured path that holds no
`indexed.toml` is reported as such rather than replaced by a different
repository. Two clients in two repositories still get two different, correct
answers.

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

### Claude Code (CLI, VS Code, JetBrains)

Works across all Claude Code surfaces — CLI, VS Code extension, and JetBrains plugin.
One command registers the MCP server, installs the three skills, adds a session
nudge and a `PreToolUse` hook that nudges Claude away from Grep/Glob toward
semantic search:

```bash
indexed install claude-code             # server + skill + hook
indexed install claude-code --dry-run   # print the plan, write nothing
indexed install claude-code --remove    # undo exactly what it installed
indexed install claude-code --home /data/agent-home  # collections in /data/agent-home/.indexed
```

It writes a *user-scope* server (available in every project) using the absolute
path of the running `indexed` executable, and writes these files:

| Path | What it owns |
| --- | --- |
| `~/.claude.json` | the `mcpServers.indexed` entry |
| `~/.claude/skills/index-use/SKILL.md` | the `index-use` skill |
| `~/.claude/hooks/indexed-suggest-mcp.sh` | the nudge hook script |
| `~/.claude/settings.json` | the `PreToolUse` group that runs that hook |
| `~/.claude/indexed-install.json` | the manifest: what was installed, by which version |
| `~/.claude/skills/index-create/`, `index-update/` | the other two skills |
| `~/.claude/hooks/indexed-session-start.sh` | the session nudge script |
| `~/.claude/settings.json` | also the `SessionStart` group that runs it |
| `~/.claude/indexed-plugin.json` | the manifest for the skills and session nudge |

Everything else in those files — other servers, other hooks, `projects`,
credentials — is preserved, and each rewritten file keeps a `.bak` beside it.
Safe to run twice: an existing install is upgraded in place, never duplicated.
`--remove` deletes only the artifacts above (and only ones it recognises as its
own) and prunes the directories it emptied.

The hook is silent unless indexed actually has collections (the collections root
this install points at, or a `.indexed/collections.json` workspace pointer), so it
costs nothing on a machine that does not use indexed. It only *adds context* to
Grep/Glob calls — it never approves, blocks or prompts, so your permission rules
and directory prompts behave exactly as before. Set
`INDEXED_HOOK_LOG=/path/to/log` to trace its firings.

Or install it as a Claude Code plugin, which also carries the `index-create`,
`index-use` and `index-update` skills and updates by repository commit:

```bash
claude plugin marketplace add LennardZuendorf/indexed
claude plugin install indexed@indexed
```

The plugin's MCP server is provided by the plugin, so its tools are namespaced
`mcp__plugin_indexed_indexed__search` and
`mcp__plugin_indexed_indexed__search_collection` rather than `mcp__indexed__*`.

Restart Claude Code, then use `/index-use`.

Manual alternative (registers the server only — no skill, no hook):

```bash
claude mcp add indexed -s user -- indexed mcp run
```

To add it per project instead, create or edit `.mcp.json` in your project root:

```json
{
  "mcpServers": {
    "indexed": {
      "command": "indexed",
      "args": ["mcp", "run"]
    }
  }
}
```

The installed skill documents the `indexed.search/1` result shape; the full
contract is in [docs/reference/search-output.md](docs/reference/search-output.md).

### Codex CLI

One command registers the MCP server, installs the `index-use` skill and adds a
`PreToolUse` hook that nudges Codex away from shell `grep`/`rg` toward semantic
search:

```bash
indexed install codex             # server + skill + hook
indexed install codex --dry-run   # print the plan, write nothing
indexed install codex --remove    # undo exactly what it installed
indexed install codex --home /data/agent-home  # collections in /data/agent-home/.indexed
```

It writes a *user-scope* server (available in every project) using the absolute
path of the running `indexed` executable, into `~/.codex` — or `$CODEX_HOME`
when you set one:

| Path | What it owns |
| --- | --- |
| `~/.codex/config.toml` | the `mcp_servers.indexed` table |
| `~/.codex/skills/index-use/SKILL.md` | the `index-use` skill |
| `~/.codex/hooks.json` | the `PreToolUse` group that runs the nudge hook |
| `~/.codex/indexed/indexed-nudge.sh` | the nudge hook script |
| `~/.codex/indexed-install.json` | the manifest: what was installed, by which version |
| `~/.codex/skills/index-create/`, `index-update/` | the other two skills |
| `~/.codex/hooks/indexed-session-start.sh` | the session nudge script |
| `~/.codex/hooks.json` | also the `SessionStart` group that runs it |
| `~/.codex/indexed-plugin.json` | the manifest for the skills and session nudge |

`config.toml` is hand-edited TOML, so the installer edits it as *text*: only its
own table block is ever written or deleted, and everything else — comments,
spacing, `projects`, other servers — stays byte for byte. (This is deliberate:
`codex mcp add` re-serialises the whole `[mcp_servers]` region and drops the
comments inside it.) Files the command rewrote keep a `.bak` beside them, and
running it twice upgrades in place rather than duplicating. `--remove` deletes
only the artifacts above, only ones it recognises as its own, and puts the rest
of `config.toml` back exactly as it was.

Codex does not run a hook until it is trusted. By default the install leaves
that to you: run `/hooks` in Codex and trust the indexed entries. With
`--approve-hooks` the installer asks Codex for the hash it computed
(`codex app-server` → `hooks/list`) and records it in `config.toml` — the same
write Codex's TUI makes when you approve a hook. If `codex` is not on `PATH`, the
install still completes and says the hook needs a one-time approval.

Codex has no Grep/Glob tool: it searches through the shell. So the installed hook
watches `Bash` (and the platform equivalents), and when the command line looks
like a recursive text search while indexed has collections, it adds a reminder
pointing at `mcp__indexed__search`. It is silent for anything else — non-search
commands, commands already using `indexed`, machines with no collections — and
it never approves, blocks or prompts. Set `INDEXED_HOOK_LOG=/path/to/log` to
trace its firings.

Restart Codex; the `index-use` skill is listed and the nudge hook runs on shell
search commands.

Manual alternative (registers the server only — no skill, no hook):

```bash
codex mcp add indexed -- indexed mcp run
```

The installed skill documents the `indexed.search/1` result shape; the full
contract is in [docs/reference/search-output.md](docs/reference/search-output.md).

### OpenCode

Same four commands, against OpenCode's own config dir (`$OPENCODE_CONFIG_DIR`,
else `$XDG_CONFIG_HOME/opencode`, else `~/.config/opencode`):

```bash
indexed install opencode             # server + skill + context nudge
indexed install opencode --dry-run   # print the plan, write nothing
indexed install opencode --remove    # undo exactly what it installed
indexed install opencode --home /data/agent-home  # collections in /data/agent-home/.indexed
```

| Path | What it owns |
| --- | --- |
| `opencode.json` (or `opencode.jsonc`) | the `mcp.indexed` server entry |
| `skills/index-use/SKILL.md` | the `index-use` skill |
| `plugins/indexed-nudge.js` | the context nudge plugin |
| `indexed-install.json` | the manifest: what was installed, by which version |
| `skills/index-create/`, `skills/index-update/` | the other two skills |
| `indexed-plugin.json` | the manifest for those two skills |

The server goes under the flat `mcp.indexed` key. This build normalises that into
`mcp.servers` in memory, and public opencode 1.x only understands the flat form,
so one file serves both. Tested against opencode v2.3.2
(`@opencode/cli@2.3.2`); the plugin API it uses is the 2.x one.

The config is hand-edited JSONC, and OpenCode never rewrites it — no command, not
even loading a server, touches the bytes. So the installer splices *text*: only
the `indexed` member is written or deleted, and comments, key order, indentation
and CRLF endings all survive. `--remove` puts the file back byte for byte, and
prunes the `mcp` block only if this install created it. Each file the command
rewrites has a `.bak` of its previous contents beside it (last write only), and
a second run upgrades in place rather than duplicating.

There is no hook-trust gate on this host: a plugin is a bare `.js` file in
`plugins/`, which OpenCode imports and calls `setup()` on with no prompt, no hash
and no approval marker. So there is nothing to approve after installing, and the
command writes each file exactly once. The plugin registers a
`session.hook("context")` handler (2.x) and a `server()` system transform (1.x),
and only ever appends a paragraph to the system prompt — it registers no
permission or tool hook, so it cannot allow, deny or rewrite a tool call. It is
silent unless indexed has collections and an `indexed.toml` sits at or above the
project or in the pinned workspace. Every filesystem read is wrapped, so a broken install cannot break a session. Set
`INDEXED_HOOK_LOG=/path/to/log` to append one JSON line per firing.

Code Mode is on by default in OpenCode, so the skill teaches
`await tools.indexed.search({ query: "..." })` (and
`tools.indexed.search_collection({...})`) inside the `execute` tool, with the
flat `indexed_search` named for `codemode: false` installs. The skill text is
advertised from `skills/index-use/SKILL.md`; the directory name is the skill id.

Restart OpenCode; the `index-use` skill is advertised and the nudge plugin loads
from `plugins/`.

Manual alternative (registers the server only — no skill, no plugin):

```bash
opencode mcp add --global indexed -- indexed mcp run
```

The installed skill documents the `indexed.search/1` result shape; the full
contract is in [docs/reference/search-output.md](docs/reference/search-output.md).

### Cursor / Windsurf / Other Agents

Add to your agent's MCP configuration file:

```json
{
  "mcpServers": {
    "indexed": {
      "command": "indexed",
      "args": ["mcp", "run"]
    }
  }
}
```

### Claude Desktop

Add to `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "indexed": {
      "command": "indexed",
      "args": ["mcp", "run"]
    }
  }
}
```

### Server Mode

```bash
# HTTP server mode
indexed mcp run --transport http --port 8000
```

### Keeping an MCP server fresh

An MCP server is long-lived, so there is no per-collection command to run. Turn the
[`index watch`](#watching-a-collection) watcher on for the server with an opt-in switch
(**off by default** — nothing changes if you don't set it):

```toml
[mcp]
watch_enabled = true
watch_debounce_seconds = 2.0
watch_poll_interval_seconds = 2.0
```

With it on, `indexed-mcp run` plans a watcher for **every `localFiles` collection that exists
at startup**: an edit, new file or deletion shows up in `search` within roughly one poll
(`watch_poll_interval_seconds`), one quiet period (`watch_debounce_seconds`) and the update
pass itself — with no manual `index update` and no server restart. A startup catch-up pass
also indexes edits made while the collection was not watched.

The watched set is fixed at startup: a collection created *while the server is running* is
not watched, and is picked up on the next restart — the set is never re-planned behind you.
Remote collections (Jira, Confluence, Outline, Notion, GitHub, Slack) are never watched: only local files
have a change signal. All but Slack are [refreshed on a timer](#refreshing-remote-sources) instead.

Its cost is one background thread per watched collection, held for the lifetime of the
server. Those threads come from the event loop's default pool, which is capped at
`min(32, CPU count + 4)`: collections past that cap wait without refreshing instead of
starting. A watcher that fails three update passes in a row also stops for that collection —
the server keeps serving the last good index, and only a restart starts it again. Same
caveats as the CLI: the server is a single writer per collection, and a source directory that
disappears keeps the last good index rather than emptying the collection.

### Refreshing remote sources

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
  `refresh = "30m"` or `"off"` ([`version = 2`](#declaring-sources-version--2)); if several ask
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

### What an update deletes

`indexed index update`, manual or by the server, makes a remote collection mirror its source.
It reads only new or changed documents, re-embeds only changed text, and **removes** documents
that are deleted, archived or no longer match the query, selection or filters the collection
was created with (a query like `updated >= -30d` therefore drops issues as they age out).

Each document is first confirmed with the source, and anything inconclusive is kept. A failed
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

## Supported Sources

| Source | Description |
|--------|-------------|
| **Local Files** | `.pdf`, `.docx`, `.pptx`, `.md`, code files, images, and 25+ formats |
| **Jira** | Cloud and Server/Data Center with JQL filtering |
| **Confluence** | Cloud and Server/Data Center with CQL filtering |
| **Outline Wiki** | Cloud or self-hosted, with attachments and OCR |
| **Notion** | Pages and database rows shared with an integration, with attachments, OCR and page comments |
| **GitHub** | Issues, PR threads, and Projects v2 boards — github.com, GHE, or self-hosted GHES; whole conversation (paginated past 100 comments, explicit truncation past 1000); project single-select and text fields |
| **Slack** | Listed channels, by name or ID; threads and daily messages with permalinks. DMs are not indexed |

### Notion

Create an integration at notion.so/my-integrations, share the pages to index with it, and
set `NOTION_TOKEN` (environment or `.env`, never TOML). Without a selection, everything
shared with the integration is indexed. Narrow it with the options of
`indexed index create notion`, or in `config.toml`:

```toml
[sources.notion]
pages = ["<id or URL>"]       # these pages and everything under them
databases = ["<id or URL>"]   # every row of these, with its subpages
exclude = ["<id or URL>"]     # leave out a page tree or a database; wins over both

[sources.notion.database_filters."<database id>"]   # a Notion filter object
property = "Status"
status = { does_not_equal = "Draft" }
```

`pages` and `databases` add up. A filter narrows a database already in the selection.
`indexed index update` replays the selection the collection was created with, so create it
again to change it.

### Slack

Create an internal app in your own workspace with the bot scopes `channels:history`,
`channels:read`, `users:read` and `files:read`, plus `groups:history` and `groups:read` for private
channels. Apps distributed outside the Marketplace get 1 request per minute. A bot token reads
only the channels it has joined (`/invite`). Set `SLACK_TOKEN` in `.env` or the environment
(there is no `--token` flag, and never TOML), then run `indexed index create slack --channel general -c slack`.

`indexed index update` re-reads every listed channel, so new, edited and deleted messages are
picked up (about 20 minutes per 1,000 threads). Messages Slack no longer returns leave the
index. DMs are not indexed.

By default the last 365 days and the newest 500 threads per channel are indexed; change this with
`--max-age-days` and `--max-threads` (`0` for no limit), re-creating an existing collection with `--force`.

Besides message text and attachments, this indexes:

- tables and file names, also in messages that have text;
- the contents of files shared in messages (text, HTML and canvases, and PDF, DOCX, PPTX and
  XLSX), added to that message's thread or day. Images, audio, video, other formats and files
  over 10 MB give their name only;
- each channel canvas, as its own result linking to the canvas. The age and thread limits do
  not apply to it.

Canvases and file contents need the `files:read` scope; add it and reinstall the app, or turn
them off with `--no-include-files`. The token is sent only to Slack's API and file hosts. Slack
Lists are not indexed. Not yet verified against a live Slack workspace.

To declare the source in `indexed.toml` (the token still comes from `SLACK_TOKEN`):

```toml
[sources.acme-chat]
type = "slack"
channels = ["general", "C0123456789"]
max_age_days = 365      # optional; 0 for no limit
max_threads = 500       # optional; 0 for no limit
include_files = true    # optional
```

## Installation

Requires **Python 3.14** and **[uv](https://docs.astral.sh/uv/)**. Pass `--python 3.14`:
without it, uv may quietly install an older release that still accepts your
default interpreter. 3.15 is not supported yet, because `onnxruntime` publishes
no `cp315` wheel.

```bash
uv tool install --python 3.14 indexed-sh
```

This installs `indexed` as a global CLI tool from [PyPI](https://pypi.org/project/indexed-sh/).

```bash
indexed --version   # prints the installed version, e.g. 0.0.11
```

Then run the one-time setup, which creates `~/.indexed`, validates your config,
and fetches the default embedding model into the HuggingFace cache:

```bash
indexed init
```

`indexed init` fetches only the files the embedder loads — the ONNX export it
runs by default, the safetensors weights it falls back to, the tokenizer, and the
configs the sentence-transformers modules read — about 178 MB on a clean cache.
It does not fetch the repository's other exports (OpenVINO, TF, the quantised
ONNX, the torch `.bin`), so setup stays bounded to the model files that loading
actually reads. It is idempotent.

Skipping it is safe, and it defers nothing beyond that download: the first
`index create` fetches the same ~178 MB at that moment instead. Neither path ever
pulls the whole repository, and after that one download every command reads the
cache and works offline. A cache from an older release has no ONNX export:
re-running `indexed init` fetches just that one file (90 MB) and switches the
search path over — no `--force`, no weight re-download.

<details>
<summary>Alternative: run without installing</summary>

```bash
uvx --python 3.14 --from indexed-sh indexed index search "your query"
```

</details>

<details>
<summary>Alternative: install from source</summary>

```bash
git clone https://github.com/LennardZuendorf/indexed.git
cd indexed
uv sync
uv run indexed --help
```

</details>

### Upgrading to partial sync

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

#### Not yet checked against live services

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

## Usage

```bash
# Setup
indexed init                              # model + data dirs; builds what indexed.toml declares

# Create collections (Jira/Confluence auto-detect Cloud vs Server from --url)
indexed index create files --collection my-project --path ./src
indexed index create jira --collection jira-issues --url https://your-domain.atlassian.net
indexed index create confluence --collection wiki --url https://your-domain.atlassian.net/wiki
indexed index create outline --collection docs
indexed index create notion --collection notes   # needs NOTION_TOKEN
indexed index create slack --collection chat --channel general   # needs SLACK_TOKEN
indexed index create github --collection my-repo --repo owner/repo

# Search
indexed index search "authentication flow"
indexed index search "bug reports" --collection jira-issues
indexed index search "why was this refactored" --rerank
indexed index search "authentication flow" --json        # indexed.search/1 payload
indexed index search "recent work" --changed-since HEAD~5  # files collections
indexed index search "who wrote this" --git-provenance
indexed index search "who wrote these lines" --git-line-blame
indexed index search "what changed lately" --git-rerank
indexed index search "auth" --freshness                    # warn if the index is behind
indexed index search "authentication flow" -i            # browse the hits
# A filter a collection cannot honour warns per collection, never silently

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

### Search results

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

### Bare commands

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

### Scripts and agents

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
[`docs/reference/cli-output.md`](docs/reference/cli-output.md). The `--json` and
`--simple-output` payloads and the MCP tools are unchanged; `--simple-output` still
removes a collection without `--force`.

### Remote embeddings and other vector stores (opt-in)

By default everything runs on your machine. These choices are extras:

```bash
uv tool install "indexed-sh[openai,qdrant]"   # only the ones you need
# stores: qdrant, pgvector, milvus, weaviate
# providers: openai, ollama, cohere, voyage, gemini, azure, mistral, bedrock
```

```toml
[core.v2.embedding]
provider = "openai"                       # any OpenAI-compatible endpoint
model_name = "text-embedding-3-small"
# base_url = "http://localhost:11434/v1"  # Ollama, LiteLLM, vLLM, LM Studio

[core.v2.storage]
vector_store = "qdrant"                   # or "simple" (default), see the table
# url = "http://localhost:6333"
```

| `vector_store` | `url` | Secret |
|---|---|---|
| `qdrant` | server; unset runs inside the collection | `INDEXED_QDRANT_API_KEY` |
| `milvus` | Milvus or Zilliz Cloud; unset runs Milvus Lite (not on Windows) | `INDEXED_MILVUS_TOKEN` |
| `weaviate` | required, `http(s)://host:8080`; gRPC on 50051, or add `?grpc_port=N` | `INDEXED_WEAVIATE_API_KEY` |
| `pgvector` | required, `postgresql://user@host:5432/db` | `INDEXED_PGVECTOR_PASSWORD` |

Supabase is Postgres with pgvector: use `vector_store = "pgvector"` with the
project's session-pooler connection string without its password, such as
`postgresql://postgres.<ref>@aws-0-<region>.pooler.supabase.com:5432/postgres`,
and put the password in `INDEXED_PGVECTOR_PASSWORD`.

Each provider has an extra of the same name. Set `provider` and `model_name`, plus
the settings below. A key in `INDEXED_EMBEDDING_API_KEY` replaces the provider's own.

| `provider` | Settings | Key | Sends to |
|---|---|---|---|
| `openai` | `base_url` (optional) | `OPENAI_API_KEY` | api.openai.com or `base_url` |
| `ollama` | `base_url` (optional) | `INDEXED_EMBEDDING_API_KEY` (optional; `OLLAMA_API_KEY` is never sent) | `http://localhost:11434` or `base_url` |
| `cohere` | `base_url` (optional) | `COHERE_API_KEY` or `CO_API_KEY` | api.cohere.com or `base_url` |
| `voyage` | none | `VOYAGE_API_KEY` | api.voyageai.com, or ai.mongodb.com for `al-` keys |
| `gemini` | `project` and `location` for Vertex AI (optional) | `GEMINI_API_KEY` or `GOOGLE_API_KEY`; Vertex uses Google application default credentials | Google |
| `azure` | `base_url`, `deployment`, `api_version` | `AZURE_OPENAI_API_KEY` (Azure hosts only) | `base_url` |
| `mistral` | none | `MISTRAL_API_KEY` | api.mistral.ai |
| `bedrock` | `region` | AWS credentials: `AWS_*` variables, `~/.aws` or the machine's role | `bedrock-runtime.<region>.amazonaws.com` |

- **LiteLLM.** Run its proxy and use `provider = "openai"` with its `base_url`.
- **Bedrock.** Cohere models embed only the first 2048 characters of each text.
- **Voyage** also downloads the model's tokenizer from huggingface.co.

Put these settings in `~/.indexed/config.toml` (or `INDEXED__*` variables). Keys
go in the environment or `~/.indexed/.env`, never in `config.toml`:
the provider keys above (a provider's own key is sent only to that provider),
`INDEXED_EMBEDDING_API_KEY` and the store secrets in the table.

A repository's own `./.indexed/config.toml`, `./.indexed/.env` and `./.env` cannot
opt in. Indexed refuses remote settings there, and ignores remote keys, proxy and
TLS variables from those dotenv files.

- **What leaves your machine.** A remote provider receives document text and
  queries. A remote store receives vectors and opaque ids, not text or paths
  (vectors can still reveal something about the text). Indexed warns with the host.
- **A collection keeps what built it.** A remote one works only while your config
  names the same provider or store URL. Changing the model means rebuilding.
- **Limits.** `min_relevance` is calibrated on the default model; try
  `--min-relevance 0` with another. Git-checkout indexes cannot use a store server.

### Collections from the v1 engine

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

### Sharing collections between workspaces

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
the same way; `--collection NAME` still searches outside them, with one
warning line. Without the file nothing changes: every collection in the store is
in scope.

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
it cannot report a per-entry gap. `index create` never edits the file: a
collection created in a repo with a definition warns that it is outside the scope
until you list it — unless the definition already names it, which is exactly the
bootstrap. Names are what travel: a stable id binds one machine's registry
record, so a definition meant for other clones lists names (`use` accepts both).

#### Declaring sources (`version = 2`)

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
| `github` | `repos` (list of `owner/name`) | `url` (Enterprise host) |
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
keeps working with one warning naming `indexed.toml`, and is removed in the next
minor.

For the full CLI reference and configuration guide, see the [documentation](https://indexed.sh/docs).

### Editor setup (LSP)

`indexed lsp` is a stdio server over the **same storage as the CLI**. Start it from the
project root; a workspace `.indexed` store needs `indexed --local lsp`. VS Code has no
built-in hook, so register the command in a generic LSP client extension's `settings.json`:
`{"indexed": {"command": "indexed", "args": ["lsp"]}}`; Neovim 0.11+:
`vim.lsp.start({ name = "indexed", cmd = { "indexed", "lsp" } })`; Zed and Helix take the
same command and args. Diagnostics are `not-in-any-collection` and `index-stale` —
severity Information, source `indexed`. There is no per-keystroke sync
(`textDocumentSync.change: 0`): the server reads the file from disk, by design.
Definition returns at most 5 locations (a whole-file range when the source has no line
span); references at most 50.

### Watching a collection

`indexed index watch <collection>` (or `-c/--collection`) first runs an incremental update
to catch up, then polls the source directory and updates once a burst of edits goes quiet,
so edits, new files and deletions show up in search without a manual `index update`. It
only works for `files` collections (remote sources have no local change signal) — any
other source type is refused with **exit 2** — and it is **opt-in**: nothing starts it
except typing the command, it runs in the foreground, and Ctrl-C is the off switch — no
daemon, no service, no config flag. `--once` runs a single update pass and exits instead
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

Tune the cadence with `--debounce` / `--poll-interval` (seconds; both default to 2.0), or
in config:

```toml
[watch]
debounce_seconds = 2.0
poll_interval_seconds = 2.0
```

Serving the same collections to a long-lived MCP server, where a per-collection command has
nowhere to run? The server takes the same watcher behind an opt-in `[mcp]` switch — see
[Keeping an MCP server fresh](#keeping-an-mcp-server-fresh) for the keys, the startup-scope
rule and its cost.

## Roadmap

Indexed today runs parallel semantic indexes per source. The direction is one merged
local index per project — code, docs, issues, git history, connected codebases, and
accumulated lessons/memory as one structure instead of several. See
[`docs/spec/concepts/vision.md`](docs/spec/concepts/vision.md) and the [project graph plan](docs/spec/concepts/knowledge-graph.md) for what's shipped
vs. planned.

## Documentation

- [CLI machine output](docs/reference/cli-output.md) — the `indexed.cli/1` envelope, error codes and per-command data
- [Search result reference](docs/reference/search-output.md) — the `indexed.search/1` payload that `--json` and the MCP tools return, field by field
- [Expand a hit into context](docs/reference/expand-output.md) — the `indexed.ref/1` token you store, the bounded `indexed.expand/1` window, and the stale-reference contract
- [Full Documentation](https://indexed.sh/docs) — CLI reference, configuration, and guides
- [Guides](https://indexed.sh/guides) — tutorials and use cases
- [Issue Tracker](https://github.com/LennardZuendorf/indexed/issues) — report bugs or request features

## Contributing

```bash
git clone https://github.com/LennardZuendorf/indexed.git
cd indexed
uv sync --all-groups
uv run task check            # what a PR runs for your changes
uv run task check -- --all   # everything
```

`task lint`, `task test` and `task e2e` run the parts on their own. A weekly
workflow benchmarks `main` against the last release (`task bench`).

Retrieval quality has its own measurement: a pinned corpus and judged query set
with hit-rate@k / MRR, so a ranking change can be compared instead of argued
about. Reproduce the committed baseline and compare against it:

```bash
uv run indexed-eval run --out /tmp/report.json
uv run indexed-eval compare --report /tmp/report.json
```

See [`eval/README.md`](eval/README.md) for provenance, the metric definitions and
the measured baseline.

See [`AGENTS.md`](AGENTS.md) and [`docs/spec/tech.md`](docs/spec/tech.md) for architecture details.

## License

See [LICENSE](./LICENSE) file for details.

## Credits

The Core v1 implementation is based on [documents-vector-search](https://github.com/shnax0210/documents-vector-search) by shnax0210, licensed under MIT and modified extensively.

---

**[indexed.sh](https://indexed.sh)** · Star the repo if you find it useful!
