---
type: feature-product
feature: mcp-request-scope
sibling: tech.md
parent: ../../product.md
updated: 2026-12-27
---

# Feature: MCP Request Scope — Product

**Parent:** issue [#345](https://github.com/LennardZuendorf/indexed/issues/345) ·
milestone [#229](https://github.com/LennardZuendorf/indexed/issues/229) ·
builds on [workspace-selection](../workspace-selection/product.md).

## Problem

One `indexed mcp run` process serves many agent clients — one per editor
window, one per CLI agent, several at once. Until now the process resolved *one*
workspace at startup from its own working directory and reused it forever, so
the workspace of whichever client happened to configure the server last decided
what **every** client searched. Two agents in two repositories shared one
answer, and neither could tell.

## Outcome

Every MCP request carries its own scope. The client declares the directories it
is working in (MCP **roots**); for each request the server takes those roots,
finds the nearest committed `indexed.toml` at or above them, and serves exactly
that definition's selection from the one global store. Two clients under two
definitions, connected to the same long-lived server, see two different, correct
answers — and neither can see the other's collections.

A client that cannot answer roots (no capability, no reply) is served from an
explicit default instead: `indexed install <host>` writes `INDEXED_WORKSPACE`
into the entry it creates, and `indexed mcp run --workspace <path>` covers
hand-written configs. That default is a fallback, never a lock — a client that
does answer roots always gets its own per-request scope.

A request no definition places searches the whole global store and says so
([init-setup](../init-setup/product.md) R1, R3). A failure to place it is not an
absence: roots that disagree or go unanswered, and broken files or paths, stay
errors the agent can read.

## Requirements

- **R1 — Scope is per request, never process state.** Each tool call and each
  resource read resolves scope fresh: the flag, then that request's own roots,
  then the installer's env default, then the server's working directory.
  Nothing is carried over from the previous request or cached at startup, and
  an answered roots list always outranks the env the installer wrote.
- **R2 — One definition, resolved like the CLI and the LSP.** The same discovery
  rule (`find_definition`: nearest `indexed.toml`, stopping before `$HOME`) and
  the same resolver. Two clients in two worktrees of one repository, on branches
  with different definitions, each see their own.
- **R3 — Search and status agree.** `search`, `search_collection`, the
  `resource://collections*` resources and the per-collection resource all apply
  the same scope to the same request; there is no path where search is scoped but
  status is not.
- **R4 — Absence reads the whole store; failure is named.** *Superseded
  2026-12-27 by the owner's request: "we should always default to our global".*
  A request no source places (no definition from the flag, roots, env or working
  directory) searches every collection of the global store. Conflicting
  definitions, a malformed file, a configured path that is not a directory, an
  unmatched tool `workspace` and an advertised but unanswered `roots/list` (when
  no definition is found elsewhere) get a documented error envelope. A request
  never inherits another request's scope.
- **R5 — A definition is a boundary over MCP, unlike the CLI's default.**
  *Narrowed 2026-12-27, same request.* Under a definition an out-of-scope name
  is an error, where the CLI runs an explicit `--collection` with a warning.
  Without one the whole store is in scope, so such a client can read every
  global collection, including other projects'.

## Non-goals

- Multi-user authentication, per-request quotas, per-request engine/search
  overrides — [#229](https://github.com/LennardZuendorf/indexed/issues/229).
- Installer/plugin lifecycle changes ([#348](https://github.com/LennardZuendorf/indexed/issues/348)):
  making each generated MCP client config advertise roots is installer work, not
  resolution work. This feature states the requirement; the installer follows.
- Writing scope: the server never creates or edits an `indexed.toml`.
