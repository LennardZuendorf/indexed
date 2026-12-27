---
name: index-create
description: Create a new semantic search index (collection) from local files, Jira, Confluence, Outline, GitHub, Notion, or Slack using the indexed CLI. Use when setting up a searchable collection for a codebase or document source before searching with mcp__indexed__search.
argument-hint: [collection-name] [source-type]
allowed-tools: Bash, Read, Glob
---

Create a new indexed collection for semantic search.

## Prefer the repository's `indexed.toml`

If the repository has an `indexed.toml` with `[sources]`, or the user wants one command for
a fresh clone, do not create collections one by one: run `indexed init`, which builds every
declared source that is missing. In a Git repository without a definition,
`indexed init --write-definition` creates one for the local files and builds it. Ask before
you pass `--trust-host <host>`: it lets your token go to that host. A collection created by
hand is outside an existing `indexed.toml`'s scope until the file lists it.

## Existing Collections

!`indexed index inspect 2>/dev/null || echo "No collections yet."`

## Available Source Types

- **files** — Local files and directories (most common for codebases)
- **jira** — Jira issues (requires credentials in `.env`)
- **confluence** — Confluence pages (requires credentials in `.env`)
- **outline** — Outline wiki, Cloud or self-hosted (`OUTLINE_API_TOKEN`)
- **github** — GitHub issues, pull requests and Projects v2 boards (`GITHUB_TOKEN` or `gh auth token`)
- **notion** — Notion pages and databases shared with an integration (`NOTION_TOKEN`)
- **slack** — Slack channels the bot has joined, not DMs (`SLACK_TOKEN`)

## Commands

### From local files
```bash
indexed index create files -c <collection-name> -p <path>
```

Common options:
- `-c, --collection` — Collection name (default: `files`; pick a specific one)
- `-p, --path` — Root directory or file path
- `--include <regex>` — Regex patterns to include (repeatable)
- `--exclude <regex>` — Regex patterns to exclude (repeatable)
- `--force` — Overwrite existing collection with same name
- `--fail-fast/--no-fail-fast` — Stop on first read error

Example for a Python codebase:
```bash
indexed index create files -c my-code -p ./src \
  --include '\.py$' \
  --exclude '__pycache__|\.pyc$'
```

### From Jira
```bash
indexed index create jira -c <collection-name>
```

### From Confluence
```bash
indexed index create confluence -c <collection-name>
```

### From Outline
```bash
indexed index create outline -c <collection-name>
```

### From GitHub
```bash
indexed index create github -c <collection-name> --repo <owner/repo>
```

With `--repo`, pull requests are left out unless you pass `--include-pull-requests`.
`--project <owner/number>` indexes everything on the board, pull requests included.

### From Notion
```bash
indexed index create notion -c <collection-name>
```

### From Slack
```bash
indexed index create slack -c <collection-name> --channel <name-or-id>
```

`--channel` is repeatable. The default is the last 365 days and the newest 500 threads per
channel (`--max-age-days`, `--max-threads`; `0` for no limit).

## Make it searchable over MCP

Without an `indexed.toml`, the MCP server searches every collection in
`~/.indexed`, so a new one is found at once. With one, the MCP server searches only
what it lists, and creating a collection does not add it. To scope a repository, put
the file at its root (commit it) and list the collection by name:

```toml
version = 1

[collections]
use = ["<collection-name>"]
```

If the file already exists, add the name to `use`. On a terminal,
`indexed init` offers to set up a new file for you.

## After Creation

Verify the collection was created:
```bash
indexed index inspect <collection-name>
```

Then use `/index-use` or `mcp__indexed__search` to query it — or
`mcp__plugin_indexed_indexed__search` when the Claude Code plugin provides the
server (see `/index-use`).
