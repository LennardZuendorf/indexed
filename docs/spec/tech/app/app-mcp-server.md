---
type: tech
updated: 2026-12-27
applies: "src/indexed/mcp/**"
---

# MCP Server

Embedded `FastMCP` server (`src/indexed/mcp/`), decomposed into
`server.py`, `tools.py`, `resources.py`, `formatting.py`, `config.py`,
`scope.py`, `trail.py`, `links.py`, `refresh.py`. Uses the same `core.engine` facade + `ConfigService` as the CLI — agent
sees what the user sees.

One process serves many clients, so **scope is per request**: every tool call and
resource read resolves at most one committed `indexed.toml` (`mcp/scope.py`) and
serves that selection from the global store, or the whole store when none applies. Sources, in order: `--workspace`,
the client's MCP roots when it answers, `INDEXED_WORKSPACE` (what
`indexed install <host>` writes into the entry — the default for a client the
protocol cannot place, never a lock on one that answers roots), the nearest
`indexed.toml` above the working directory, then the whole global store, which the
search payload states in `scope`. Failures (two definitions, a broken file, a path
that is not a directory, unanswered roots) are named error envelopes. The roots
call is bounded, so a client that never answers never hangs the tool. See
[features/mcp-request-scope](../../features/mcp-request-scope/tech.md).

The lifespan's `CliContext` is **not** the request scope; it is resolved once at
startup for the watcher's root only.

With `refresh_enabled` the lifespan also runs the refresh scheduler, which every resolved
definition registers with; the whole-store fallback does not
([features/background-refresh](../../features/background-refresh/tech.md)).
