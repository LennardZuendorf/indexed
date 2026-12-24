---
type: tech
updated: 2026-12-24
applies: "src/indexed/cli/**"
---

# Coding-agent installers (`install <host>`)

`indexed install <host>` registers the MCP server with an agent host;
`--remove` takes exactly that back out. Nine hosts are supported, and they are
**data, not nine programs**: `indexed.cli.installer.spec` holds one `HostSpec`
per host — config path (with the host's own env override), format, the key path
the server entry lives at, how that entry is spelled, and the documentation
that states both — and `indexed install --help` lists exactly the descriptors
in that table. Adding a host is a descriptor, not an installer.

```
spec.py      the registry: nine HostSpec values, each with its citation
formats.py   splice one entry into JSON / JSONC / YAML, leaving the rest alone
engine.py    the one installer, uninstaller, --dry-run and change planner
cli.py       descriptor → Typer command (help text cites the descriptor's source)
plugin.py    the rest of each host's plugin: skills, session nudge, manifest
agents.py    wraps each command with its plugin; bare `indexed install`
```

| Host | Config path | Format | Entry at | How far it was proven |
|---|---|---|---|---|
| claude-code | `~/.claude.json` | json | `mcpServers.indexed` | installed on the dev box; `claude mcp list` → *Connected* |
| codex | `$CODEX_HOME/config.toml` | toml | `mcp_servers.indexed` | installed; `codex mcp list` shows the entry `enabled` |
| opencode | `$OPENCODE_CONFIG_DIR/opencode.json{,c}` | jsonc | `mcp.indexed` | installed; `opencode debug paths` confirms the config dir (its CLI needs a service port) |
| claude-desktop | per-OS `claude_desktop_config.json` | json | `mcpServers.indexed` | config written + validated; app not present |
| hermes | `$HERMES_HOME/config.yaml` | yaml | `mcp_servers.indexed` | installed; `hermes mcp list` → *✓ enabled* |
| openclaw | `$OPENCLAW_STATE_DIR/openclaw.json` | jsonc | `mcp.servers.indexed` | openclaw 2026.9.2: `mcp probe` → 6 tools |
| droid | `~/.factory/mcp.json` | json | `mcpServers.indexed` | installed; `droid mcp list` → *connected* |
| omp | `$PI_CODING_AGENT_DIR/mcp.json`, else `~/$PI_CONFIG_DIR/agent/` | json | `mcpServers.indexed` | omp 19.8.14: real turn |
| pi | `$PI_CODING_AGENT_DIR/mcp.json`, else `~/.pi/agent/` | json | `mcpServers.indexed` (+`exposure: direct`) | pi 1.11.0: real turn |

## The whole plugin

Every install adds the MCP entry, the `index-use`, `index-create` and
`index-update` skills, and a session nudge. `indexed install` with no host does
this for every *detected* agent (program on PATH, or a config directory); a
host that fails is reported and the rest continue. `--remove` reverses it.

| Host | Skills dir | Session nudge | Approval the host asks for |
|---|---|---|---|
| claude-code | `~/.claude/skills` | `SessionStart` in `settings.json` | none needed |
| codex | `$CODEX_HOME/skills` | `SessionStart` in `hooks.json` | hook trust hash (`/hooks`) |
| opencode | `<config>/skills` | `server()` system transform, every request | none needed |
| hermes | `$HERMES_HOME/skills` | `pre_llm_call`, first turn (`on_session_start` output is dropped) | shell-hook allowlist |
| openclaw | `$OPENCLAW_STATE_DIR/skills` | `before_prompt_build` plugin | `allowConversationAccess` |
| droid | `~/.factory/skills` | `SessionStart` in `settings.json`; in `hooks.json` if that already has one, because it hides the other | none needed |
| pi, omp | `<agent dir>/skills` | `before_agent_start` extension (the two APIs differ) | none needed |
| claude-desktop | — | — | has neither |

**No hook is approved for the user by default.** `--approve-hooks` records Codex's
trust hashes (both hooks), Hermes' allowlist entry and OpenClaw's
`allowConversationAccess`; without it the install says how to approve. Approval
already given is left in place on a re-run.

A re-run keeps the environment already on the `indexed` entry. Claude Code's and
Codex's `index-use` skill is replaced or removed only if its hash is one we wrote.

The nudge is silent when nothing is indexed. `<base>/indexed-plugin.json` holds
a hash of each file written: an edited file is kept and reported, `--force`
replaces it. Each command takes one `.bak` per file, of the user's original.

Verified on real binaries in temporary HOMEs against a fake model server:
claude 2.1.358, codex 0.180.0, opencode 1.19.6, droid 1.41.0, Hermes 0.19.0,
openclaw 2026.9.2, pi 1.11.0, omp 19.8.14. Not verified: interactive TUIs, the
Hermes and OpenClaw gateways, Windows, Claude Desktop.

"Not present" means exactly that: the file is written and re-parsed, and the
schema matches the host's own documentation, but no binary on the dev box could
confirm the host reads it. Do not advertise those as verified.

## Invariants

- **Read before write.** An unparseable file is a refusal naming the file and
  the parser's reason — never a rewrite.
- **Splice, don't serialise** (except plain JSON, where the host round-trips
  too): JSONC and YAML keep comments, and JSONC keeps key order, indentation and
  trailing commas. TOML is `codex`-only and keeps its byte-exact block editor.
- **Guard the result.** Every edit is re-parsed and compared with the document
  it was meant to produce, so a mis-computed offset can stop the command but
  never drop a user's setting.
- **Removal takes one entry.** `--remove` deletes the key path we own; a file
  left holding nothing at all (not even a comment) is deleted, otherwise it
  stays. A `.bak` copy is kept of any file that was overwritten.
- **A foreign entry is refused.** An `indexed` entry that points somewhere else
  is not ours; `--force` is the documented override and keeps a backup.
- **Idempotent.** A second run is a byte-for-byte no-op, so upgrading is the
  same command as installing.

## Host differences that stay load-bearing

- **Claude Code** also gets the `index-use` skill (`~/.claude/skills`) and a
  PreToolUse nudge hook registered in `~/.claude/settings.json`, matched on
  `Grep|Glob`. Claude Desktop has neither, so its install is the entry alone.
- **Codex** keeps hooks in `$CODEX_HOME/hooks.json`, matched on the shell tool
  name, and runs none until it is trusted: with `--approve-hooks` the installer reads
  the hash Codex computed back from `hooks/list` and records it in `hooks.state` instead of
  inventing one. Its `config.toml` is edited as text, so comments, spacing and
  CRLF survive `--remove` byte for byte.
- **OpenCode** may hold a JSONC config and reads `mcp.indexed` (flat) rather
  than `mcp.servers.indexed`; Code Mode names tools `tools.indexed.search`, so
  it gets its own skill text and a JS nudge plugin instead of a shell hook.
- **Hermes** reads YAML with a `${VAR}` interpolation pass; the entry is spliced
  and re-parsed against `safe_load`, so `hermes config set` edits and the user's
  comments survive.
- **OpenClaw** accepts JSON5; syntax beyond comments and trailing commas
  (unquoted keys, single quotes) is refused rather than rewritten.

Both Claude-Code-family hooks only ever emit `additionalContext` — no
`permissionDecision` — and are silent when indexed has no collections, so they
cannot change a user's permission flow. Payloads ship in the wheel via
`pyproject.toml` `force-include`; the CI `Installer smoke` steps exercise
install → upgrade → remove against a config that already holds another tool's
keys.

The three hosts that predate the registry (`claude-code`, `codex`, `opencode`)
keep their own writers for the extras above and read their path and citation
from the descriptor; a parity test pins their module constants to it.
