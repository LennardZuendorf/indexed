# Connect coding agents

`indexed install` connects nine agents. [Any other MCP client](#other-mcp-clients) takes a
short config entry by hand. What the server answers for a repository is in
[MCP server](mcp-server.md).

## Install

```bash
indexed install              # pick agents; in scripts, every agent found
indexed install --dry-run    # show each file that would change
indexed install --remove     # take it all out again
```

Each agent gets the MCP server, the `index-use`, `index-create` and
`index-update` skills, and a short nudge at session start that stays silent
until something is indexed and an `indexed.toml` sits at or above the project
(or in the workspace pinned at install). Search itself works without the file, across every
collection. Claude Desktop gets the server only. Codex, Hermes
and OpenClaw run a hook only after you approve it: the install tells you how, or
pass `--approve-hooks` to approve the indexed hooks for you. Name one agent instead with
`indexed install <host>`. Each takes `--dry-run`, `--remove`, `--force`, `--home` and
`--workspace`:

| Agent | Command | Config file it edits |
| --- | --- | --- |
| Claude Code | `indexed install claude-code` | `~/.claude.json` |
| Codex | `indexed install codex` | `~/.codex/config.toml` |
| OpenCode | `indexed install opencode` | `~/.config/opencode/opencode.json` |
| Claude Desktop | `indexed install claude-desktop` | `claude_desktop_config.json` |
| Hermes Agent | `indexed install hermes` | `~/.hermes/config.yaml` |
| OpenClaw | `indexed install openclaw` | `~/.openclaw/openclaw.json` |
| Droid (Factory) | `indexed install droid` | `~/.factory/mcp.json` |
| Oh My Pi | `indexed install omp` | `~/.omp/agent/mcp.json` |
| pi | `indexed install pi` | `~/.pi/agent/mcp.json` |

## Claude Code (CLI, VS Code, JetBrains)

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
contract is in [docs/reference/search-output.md](reference/search-output.md).

## Codex CLI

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
contract is in [docs/reference/search-output.md](reference/search-output.md).

## OpenCode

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
contract is in [docs/reference/search-output.md](reference/search-output.md).

## Other MCP clients

For Cursor, Windsurf and any other client, add this to its MCP configuration file:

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

## Claude Desktop

`indexed install claude-desktop` registers the server. To do it by hand, add this to `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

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
