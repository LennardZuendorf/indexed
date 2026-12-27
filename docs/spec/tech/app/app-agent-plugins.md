---
type: tech
updated: 2026-12-27
applies: "src/indexed/cli/installer/**, installers/**"
---

# Agent plugins

Every [install](app-agent-installers.md) adds the MCP entry, the `index-use`,
`index-create` and `index-update` skills, and a session nudge. Bare `indexed
install` does this for every detected agent (program on PATH, or a config
directory) and reports a host that fails. `--remove` reverses it.

| Host | Session nudge | Approval the host asks for |
|---|---|---|
| claude-code | `SessionStart` in `settings.json` | none |
| codex | `SessionStart` in `hooks.json` | hook trust hash (`/hooks`) |
| opencode | system transform, every request (`server()`; 1.x loads nothing else) | none |
| hermes | `pre_llm_call`, first turn (`on_session_start` output is dropped) | shell-hook allowlist |
| openclaw | `before_prompt_build` plugin | `allowConversationAccess` |
| droid | `SessionStart` in `settings.json`, or `hooks.json` if it has one (it hides the other) | none |
| pi, omp | `before_agent_start` extension (two different APIs) | none |
| claude-desktop | none; no skills either | none |

## Rules

- **The nudge needs a definition:** something is indexed, and an
  `indexed.toml` is at or above the project or in the pinned workspace. MCP search
  also answers without one, from the whole global store; the nudge stays silent there.
- **No approval by default.** `--approve-hooks` grants it; an approval already
  given survives a re-run and is withdrawn by `--remove`.
- **A re-run never repins.** Only `--home`, `--workspace` or an exported
  `INDEXED_WORKSPACE` changes the entry's environment.
- A hook program that is not ours is never registered or approved.
- `<base>/indexed-plugin.json` records a hash of each file written.

## Verified

Real binaries, temporary HOMEs, fake model server (commit `740c983`): nudge and
three skills in a project with `indexed.toml`, no nudge without one, clean
removal. claude 2.1.358, codex 0.180.0, opencode 1.19.6, openclaw 2026.9.2,
pi 1.11.0, omp 19.8.14, droid 1.41.0, hermes 0.19.0.

On `ad4c8a7` a shorter check: hosts read the entry, a disabled server and a Codex
tool table survive a re-run.

Not verified: interactive TUIs, the Hermes and OpenClaw gateways, OpenCode 2.x
turns, Windows, Claude Desktop, a model calling the search tool.
