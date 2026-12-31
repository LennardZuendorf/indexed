<div align="center">

<a href="https://indexed.sh"><img src="https://raw.githubusercontent.com/LennardZuendorf/indexed/main/docs/img/header.png" alt="indexed: context for coding agents" width="960"/></a>

### One local-first index your agent can search instead of reading files one by one

[![pypi](https://img.shields.io/pypi/v/indexed-sh?label=pypi&labelColor=2A2A30&color=2340FF)](https://pypi.org/project/indexed-sh/)
[![ci](https://img.shields.io/github/actions/workflow/status/LennardZuendorf/indexed/ci.yml?branch=main&label=ci&labelColor=2A2A30)](https://github.com/LennardZuendorf/indexed/actions/workflows/ci.yml)
[![license: Sustainable Use](https://img.shields.io/badge/license-Sustainable%20Use-5C5C66?labelColor=2A2A30)](https://github.com/LennardZuendorf/indexed/blob/main/LICENSE)

[Install](#install) · [Quick start](#quick-start) · [What you can do](#what-you-can-do) · [Knowledge graph](#explore-the-knowledge-graph) · [Connect an agent](#connect-an-agent) · [Docs](https://indexed.sh/docs) · [Guides](https://indexed.sh/guides)

</div>

indexed builds a search index over your code, docs, issues and wikis, and by default keeps it
on your machine. Coding agents such as Claude Code, Codex and OpenCode search it over MCP. You can
search the same index from the terminal and from your editor. indexed is in beta.

## Why indexed

- **Fewer files read.** An agent with grep opens file after file to find one answer. indexed
  returns the matching passage and where it is, for code down to the line.
- **A graph you and your agent can follow.** [Explore dependencies](#explore-the-knowledge-graph)
  in your browser or ask your agent which files import a module and where.
- **More than code.** The reason for a change is often in a ticket or a wiki page. Files, Jira,
  Confluence, Outline, Notion, GitHub and Slack are searched together.
- **Meaning and exact words.** By default, a search combines embeddings with BM25 keyword
  ranking. A reranking model is optional.
- **Local.** By default, embedding, storage and search run on your machine, with no account or hosted
  service. [Remote embeddings and vector stores](https://github.com/LennardZuendorf/indexed/blob/main/docs/backends.md) are opt-in.
- **Scoped to the repository.** A committed `indexed.toml` decides which collections an agent
  sees there, so one project does not answer with another project's data. Without one, a
  search covers every collection in the shared store.

## Install

You need [uv](https://docs.astral.sh/uv/) and Python 3.14. uv downloads Python if it is missing.

Install the `indexed` command (recommended):

```bash
uv tool install --python 3.14 indexed-sh
```

Or run it without installing:

```bash
uvx --python 3.14 --from indexed-sh indexed --help
```

Or run it from source:

```bash
git clone https://github.com/LennardZuendorf/indexed.git
cd indexed
uv sync
uv run indexed --help
```

Keep `--python 3.14`. Without it, uv may install an older release that still accepts your
default Python. Python 3.15 does not work, because `onnxruntime` has no build for it.

## Quick start

**1. Prepare the machine.** This downloads the embedding model, about 178 MB, once:

```bash
indexed init
```

**2. Index your repository.** Collection names are shared by all projects on the machine, so
pick a specific one:

```bash
cd acme-api
indexed index create files --collection acme-api --path .
```

**3. Optional: select the collection for this repository.** Without a file, searches cover
every collection on the machine. To limit them, say yes when step 2 offers to set up the
file, or save this as `indexed.toml` in the repository root and commit it:

```toml
version = 2

[collections]
use = ["acme-api"]
```

**4. Search:**

```bash
indexed index search "retry failed requests with backoff"
```

```text
⌜▪⌟ "retry failed requests with backoff" · acme-api · 1 hit · 1.1s

 1  retry.py                                                     0.71 ⣿⣿⣿⣿⣿⣿⣀⣀
    acme-api · src/retry.py · L6–16
    │ def call_with_backoff(send, request, attempts=3):
    │     """Send a request, retrying failures with exponential backoff."""
    │     delay = 0.5…

Next  indexed index expand iref1.eyJjIjoiYWNtZS1hcGki...
```

**5. Connect your agent.** Run this in the repository, then restart the agent and ask it about
your code:

```bash
indexed install claude-code
```

For another agent, see [Connect an agent](#connect-an-agent).

## What you can do

### Declare every source in one file

`indexed.toml` can also say how collections are built. Anyone who clones the repository then
gets the same setup from one command. Where no file applies, `indexed init` on a terminal
offers to set one up from existing collections and new sources, and
`indexed init --write-definition` writes one with your files as its source.

```toml
version = 2

[sources.acme-api]
type = "files"
path = "."

[sources.acme-issues]
type = "github"
repos = ["acme/api", "acme/web"]

[sources.acme-wiki]
type = "confluence"
url = "https://acme.atlassian.net/wiki"
query = "space = ENG"
```

```bash
indexed init
```

`init` builds what is missing and leaves the rest alone. Tokens come from the environment or
`.env`, never from this file:

| Source | What is indexed | Credentials |
|---|---|---|
| Files | Code, Markdown, PDF, DOCX, PPTX, XLSX, HTML and images | none |
| Jira | Issues matching a JQL query, Cloud and Data Center | `ATLASSIAN_EMAIL` and `ATLASSIAN_TOKEN` |
| Confluence | Pages matching a CQL query, Cloud and Data Center | `ATLASSIAN_EMAIL` and `ATLASSIAN_TOKEN` |
| Outline | Documents and attachments, Cloud or self-hosted | `OUTLINE_API_TOKEN` |
| Notion | Pages and databases shared with your integration | `NOTION_TOKEN` |
| GitHub | Issues; with `index create`, also pull request threads and Projects boards | `GITHUB_TOKEN` or `gh auth login` |
| Slack | Threads and daily messages of listed channels, not DMs | `SLACK_TOKEN` |

Jira and Confluence Data Center use other variables. See
[Sources](https://github.com/LennardZuendorf/indexed/blob/main/docs/sources.md) and
[the `indexed.toml` file](https://github.com/LennardZuendorf/indexed/blob/main/docs/indexed-toml.md).

### Search from the terminal

Search everything the repository selects, or name collections with `-c`. Each result comes with a
command that opens the text around it.

```bash
indexed index search "authentication flow"
indexed index search "bug reports" --collection acme-issues
indexed index search "bug reports" -c acme-issues -c acme-wiki   # exactly these
indexed index search "why was this refactored" --rerank
indexed index search "authentication flow" --json
```

Add `-i` to browse the hits. On a terminal, a command that is missing an argument asks for it;
[scripts get no prompts](https://github.com/LennardZuendorf/indexed/blob/main/docs/cli.md#scripts-and-agents), so `remove` needs `--force` there.

`--json` prints the payload that the MCP search tools return, so scripts and agents read one format.
`--output json` before any command gives one
[versioned envelope](https://github.com/LennardZuendorf/indexed/blob/main/docs/reference/cli-output.md), errors included.
Details: [search results](https://github.com/LennardZuendorf/indexed/blob/main/docs/reference/search-output.md),
[expanding a result](https://github.com/LennardZuendorf/indexed/blob/main/docs/reference/expand-output.md) and
[all commands](https://github.com/LennardZuendorf/indexed/blob/main/docs/cli.md).

### Explore the knowledge graph

Like [Graphify](https://github.com/Graphify-Labs/graphify), Indexed lets you explore
a codebase as a graph. Indexed records connections as it builds the collections
you search. You can go straight from a search result to the files that depend on it.

**In the browser**, open the graph and find `retry.py` from the quick start.
Choose **Imports** to see which files might need changes if you rename
`call_with_backoff`. Switch to **Links** to find guides that link to the file.
Select a connection to read the source line.

```bash
indexed graph open
```

![The Indexed repository graph showing clusters of files by folder and the connections between them](docs/img/knowledge-graph.png)

**For agents**, the MCP `links` tool can follow incoming imports to `src/retry.py`
and return the source lines to check. The agent can inspect those files without
loading the whole graph. You can run the same query in the terminal.

```bash
indexed index links --collection acme-api --file src/retry.py --direction in --relation imports --json
```

[Filter the graph](https://github.com/LennardZuendorf/indexed/blob/main/docs/knowledge-graph.md#browse-the-active-collections) ·
[See supported languages](https://github.com/LennardZuendorf/indexed/blob/main/docs/knowledge-graph.md#which-imports-appear) ·
[How Indexed builds the graph](https://github.com/LennardZuendorf/indexed/blob/main/docs/knowledge-graph.md#how-indexed-builds-the-graph)

### Search from your editor

`indexed lsp` serves the same index as a language server: symbol search, hover, go to
definition and references. It also marks files that are missing from the index or out of date.

```lua
-- Neovim 0.11+
vim.lsp.start({ name = "indexed", cmd = { "indexed", "lsp" } })
```

VS Code, Zed and Helix run the same command. See
[Editor setup](https://github.com/LennardZuendorf/indexed/blob/main/docs/editors.md).

### Use Git in a search

Limit a search to recently changed files, or see who last touched a result. `--freshness`
warns when the index is behind your working tree.

```bash
indexed index search "retry policy" --changed-since HEAD~5
indexed index search "retry policy" --git-provenance --freshness
```

Commit messages and diffs can be searched too, once you turn that on. See
[Git history](https://github.com/LennardZuendorf/indexed/blob/main/docs/cli.md#git-history).

### Ask why a line is there

indexed follows recorded links from a line of code to its commit, pull request and issue, and
names every hop it cannot find. It needs Git history turned on.

```bash
indexed index trail my-code src/app.py:42
indexed index links owner/name#12
```

Setup, MCP tools and the editor view: [Knowledge graph](https://github.com/LennardZuendorf/indexed/blob/main/docs/knowledge-graph.md).

### Share an index between repositories

Build a collection once, then list its name in any other repository on the same machine. That
repository searches it without building its own copy.

```toml
version = 2

[sources.acme-web]
type = "files"
path = "."

[collections]
use = ["acme-api", "acme-wiki"]
```

A collection built from another repository's folder is read-only here. Only its owner updates it.
See [Use another repository's collections](https://github.com/LennardZuendorf/indexed/blob/main/docs/indexed-toml.md#use-another-repositorys-collections).

### Keep the index current

Updates re-embed only what changed and remove what was deleted at the source; Slack channels
are read again in full. Run one after a commit, a checkout or a pull, or let a watcher follow your edits. Watching works for local files.
Remote sources need `update`, or an MCP server with
[refreshing turned on](https://github.com/LennardZuendorf/indexed/blob/main/docs/mcp-server.md#refreshing-remote-sources) (not Slack).
Before you upgrade existing remote collections, read [what changes](https://github.com/LennardZuendorf/indexed/blob/main/docs/cli.md#upgrading-to-partial-sync).

```bash
indexed index update           # those this repository selects (all without a file)
indexed index update --all     # every collection on the machine
indexed index watch acme-api   # update on every edit, until Ctrl-C
```

The MCP server can watch by itself with `watch_enabled = true` under `[mcp]`. See
[Keeping an MCP server fresh](https://github.com/LennardZuendorf/indexed/blob/main/docs/mcp-server.md#keeping-an-mcp-server-fresh).

## Connect an agent

Run the command inside your repository. It becomes the default for clients that do not tell the
server which project they are in.

```bash
indexed install                 # pick agents; in scripts, every agent found
indexed install --dry-run       # show each file that would change
indexed install --remove        # take it all out again
```

To set up one agent, name it:

| Agent | Command | Also adds |
|---|---|---|
| Claude Code | `indexed install claude-code` | skills, session and search nudges |
| Codex | `indexed install codex` | skills, session and search nudges |
| OpenCode | `indexed install opencode` | skills, session nudge |
| Claude Desktop | `indexed install claude-desktop` | server only |
| Hermes Agent | `indexed install hermes` | skills, session nudge |
| OpenClaw | `indexed install openclaw` | skills, session nudge |
| Droid | `indexed install droid` | skills, session nudge |
| Oh My Pi | `indexed install omp` | skills, session nudge |
| pi | `indexed install pi` | skills, session nudge |

The nudges remind the agent to search the index. They never approve or block a tool call, and
the rest of your agent's configuration stays as it is. Codex, Hermes and OpenClaw run them only
after you approve them.

Claude Code can also install indexed as a plugin:

```bash
claude plugin marketplace add LennardZuendorf/indexed
claude plugin install indexed@indexed
```

For Cursor, Windsurf and any other MCP client, add this to its MCP configuration:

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

Where no `indexed.toml` applies to a request, the server searches every collection on the
machine, and the result says so. Commit a file to limit a repository's searches.

Every file an install touches is listed in
[Connect coding agents](https://github.com/LennardZuendorf/indexed/blob/main/docs/agents.md). Tools, scope
rules and HTTP mode are in
[MCP server](https://github.com/LennardZuendorf/indexed/blob/main/docs/mcp-server.md).

## How it works

```mermaid
%%{init: {"theme":"base","flowchart":{"curve":"basis","subGraphTitleMargin":{"top":6,"bottom":14},"nodeSpacing":40,"rankSpacing":40,"padding":14},"themeVariables":{"fontSize":"14px","primaryColor":"#52525B","primaryTextColor":"#FAFAFA","primaryBorderColor":"#71717A","lineColor":"#71717A","textColor":"#FAFAFA","edgeLabelBackground":"transparent","clusterBkg":"transparent","clusterBorder":"#71717A","titleColor":"#71717A"},"themeCSS":".node rect{rx:14px;ry:14px}.cluster rect{rx:18px;ry:18px}.edgeLabel,.edgeLabel p,.edgeLabel span{color:#8B8B93;background:transparent}.edgeLabel rect,.labelBkg{background:transparent;fill:transparent}.edgeLabel foreignObject{transform-box:fill-box;translate:calc(50% + 8px) 0}"}}%%
flowchart TB
    sources("Files, issues, wiki pages")
    split("Split<br/>code: tree-sitter<br/>documents: Docling or plain text")
    embed("Embed<br/>local model by default")
    store[("Index, local by default")]
    query("Your query<br/>CLI or MCP")
    vector("Vector matches")
    keyword("Keyword matches")
    ranking("One ranking<br/>weak matches left out")
    sources -->|"connector"| split --> embed --> store
    query --> vector
    query --> keyword
    store --> vector
    store --> keyword
    vector --> ranking
    keyword --> ranking
    classDef key fill:#E4E4E7,color:#18181B,stroke:#A1A1AA,stroke-width:2px
    class store key
```

## Good to know

- **What leaves your machine.** Indexing contacts only the sources you configure, and the models
  come from Hugging Face. Passages an agent retrieves become part of its conversation, so they go
  to whichever model provider that agent uses. If you opt in to a remote embedding provider or
  vector store, it receives data too: see
  [Remote embeddings and vector stores](https://github.com/LennardZuendorf/indexed/blob/main/docs/backends.md).
- **Offline use.** With the default local backends, code and text files are indexed and searched
  without a network connection after the model download. The first PDF or image and the first
  `--rerank` download further models. Remote sources need the network to be read.
- **Tokens and hosts.** `indexed.toml` is committed and can name a host that receives your token.
  `indexed init` asks before it sends one to a self-hosted address.
- **HTTP mode has no login.** `indexed mcp run --transport http` listens on `localhost` by default.
  Do not expose it to a network you do not trust.
- **A search can come back empty.** Results below a relevance of 0.45 are hidden, and the output
  says how many. Lower the limit with `--min-relevance`.
- **Background process.** Searches share one local worker that keeps the model loaded.
  `indexed runtime stop` ends it.
- **Small repositories.** If grep already finds everything quickly, you gain little from an index.

## Documentation

- [Docs](https://indexed.sh/docs) and [guides](https://indexed.sh/guides) on indexed.sh
- [Knowledge graph](https://github.com/LennardZuendorf/indexed/blob/main/docs/knowledge-graph.md) for browser navigation, CLI and MCP queries
- [Command line](https://github.com/LennardZuendorf/indexed/blob/main/docs/cli.md): commands, watching, Git history, collections from the v1 engine
- [The `indexed.toml` file](https://github.com/LennardZuendorf/indexed/blob/main/docs/indexed-toml.md): declaring and sharing collections
- [Sources](https://github.com/LennardZuendorf/indexed/blob/main/docs/sources.md): what each connector reads, and its credentials
- [Connect coding agents](https://github.com/LennardZuendorf/indexed/blob/main/docs/agents.md) and [MCP server](https://github.com/LennardZuendorf/indexed/blob/main/docs/mcp-server.md)
- [Editor setup](https://github.com/LennardZuendorf/indexed/blob/main/docs/editors.md)
- [Design and architecture](https://github.com/LennardZuendorf/indexed/blob/main/docs/spec/tech.md)


## Dogfooding

This repository runs on its own index. `indexed.toml` names the three collections that make up
the project's working memory:

```toml
version = 1

[collections]
use = ["wiki", "issues", "code"]
```

| collection | source | what it holds |
| --- | --- | --- |
| `code` | `files`, this checkout | source, tests, docs — the thing you are editing |
| `wiki` | `files`, a local notes vault | design notes, decisions, the reasoning trail |
| `issues` | `github`, this repository | issues, open and closed, with their comments |

The three live in the shared store on your machine (`~/.indexed/data/`), not inside the
checkout, so what travels between clones is the scope above rather than the index.
`indexed index update` refreshes the collections the store holds and names every one it cannot
serve yet; `indexed index create <source> --collection <name>` builds one — `files` for `code`
and `wiki`, `github` for `issues`.

```bash
indexed init                 # model, data directory and configuration
indexed index update         # refresh the three
indexed index search "how does the relevance floor work"
indexed install --help       # connect an agent to this scope
```

A search from anywhere in this checkout spans all three, so an answer can mix a function with
the issue that asked for it and the note that explains why. If a collection still uses the
retired v1 engine, the CLI says so and prints the rebuild command with a `<source>`
placeholder; the type depends on how the collection was built — `files` for `code` and `wiki`,
`github` for `issues`.

## Contributing

Report bugs and request features in the
[issue tracker](https://github.com/LennardZuendorf/indexed/issues). To work on the code:

```bash
uv sync --all-groups
uv run task check            # what a pull request runs for your changes
uv run task check -- --all   # everything
```

Read [AGENTS.md](https://github.com/LennardZuendorf/indexed/blob/main/AGENTS.md) first. Changes to
ranking are measured against a fixed set of questions, described in the
[evaluation guide](https://github.com/LennardZuendorf/indexed/blob/main/eval/README.md).

## License

[Sustainable Use License](https://github.com/LennardZuendorf/indexed/blob/main/LICENSE): free for
internal business, personal and non-commercial use. You may share it only free of charge and for
non-commercial purposes.

The Core v1 implementation was based on
[documents-vector-search](https://github.com/shnax0210/documents-vector-search) by shnax0210,
licensed under MIT and modified extensively.
