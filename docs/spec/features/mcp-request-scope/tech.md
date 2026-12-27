---
type: feature-tech
feature: mcp-request-scope
sibling: product.md
parent: ../../tech.md
updated: 2026-12-27
---

# Feature: MCP Request Scope — Tech

**Sibling:** [product.md](product.md) · **Plan:** [plan.md](plan.md) ·
issue [#345](https://github.com/LennardZuendorf/indexed/issues/345).

## Where scope comes from

Scope is a function of the request where the protocol can supply it, and of an
explicit configuration otherwise. The sources are tried in this order:

| # | Source | Scope of the choice |
|---|---|---|
| 1 | `indexed mcp run --workspace <path>` | this server process |
| 2 | MCP **roots** (`roots/list`) | this request, when the client answers |
| 3 | `INDEXED_WORKSPACE` in the server's environment | this server process; `indexed install <host>` writes it into the entry |
| 4 | nearest `indexed.toml` at or above the server's CWD | this server process |
| 5 | the whole global store | this request |

Rows 1 and 3 are **authoritative once reached**: a configured directory that
carries no definition means the whole store, and a configured path that is not a
directory is an error. One exception only narrows: a `--workspace` folder without a
definition yields to a client root that has one. Row 2 wins over row 3 whenever the client answers: scope is a
function of the request, so the installer's env — a process-wide default
written into every host entry — must never pin a roots-capable client to the
repository the install happened to run in (the #345 behaviour, pinned by a
regression test). Row 3 is what makes an installed host work without further
setup when the client cannot answer roots. Row 4 exists for hand-written
configs and hosts that launch the server from the project directory; it is the
CLI's discovery rule, not a new one.

A root URI is a `file://` URL; anything else (a remote root) cannot hold a
worktree definition and is ignored for scope. Roots are directories, or a file
whose parent is used.

### The roots call is bounded

`ctx.session.list_roots()` is wrapped in `asyncio.wait_for(...)` with
`ROOTS_TIMEOUT_SECONDS` (0.75 s), and is skipped entirely when the client did
not advertise the roots capability at initialize. In 0.3.0 a client that
advertised roots and never replied left the tool call pending forever: the
user could not even report the failure. "Did not answer" and "answered, but no root carries a definition" both fall
through to rows 3–4; only an answered list with at least one definition decides
the scope at row 2 (and more than one distinct definition is the #345
ambiguity error).

Clients using an MCP protocol version without roots can select a workspace with
`INDEXED_WORKSPACE` or `--workspace`, or start the server in the workspace.

## Asking for roots

A client on the handshake protocol is asked with `roots/list`. A modern (2026-07-28)
request has no back-channel, so `_AskForRoots` in `server.py` answers `tools/call` and
`resources/read` with a roots request and the client retries with the answer (SEP-2322).
The background watcher cannot ask a modern client and follows no definition for it.

## Resolution (`src/indexed/mcp/scope.py`)

```
--workspace       → find_definition → 0 → roots' definition, else global store
                     (not a directory → NoRequestScopeError)
roots (answered)  → (find_definition per root) → distinct definitions
                     0 distinct  → continue (the protocol could not name a scope)
                     >1 distinct → AmbiguousRequestScopeError
                     1 distinct  → that definition
INDEXED_WORKSPACE → find_definition → 0 → global store (not a directory → NoRequestScopeError)
CWD               → find_definition → 0, or indexed's own bundled file → global store
global store      → roots advertised but unanswered → NoRequestScopeError instead
                  → a tool `workspace` argument → NoRequestScopeError instead
1 definition      → WorkspaceSelection via load_selection (same resolver as CLI/LSP)
```

- `find_definition` is the workspace-selection discovery: nearest
  `indexed.toml` at or above the root, stopping before `$HOME`. Same rule for
  CLI, LSP and MCP — the parity requirement is one fixture, three surfaces.
- Roots that resolve to **no** definition contribute nothing. A root set with
  exactly one definition is scoped to it even if another root (a scratch
  directory, a tool cache) has none.
- `RequestScope.selection` is `None` for the whole store: status gets `None`
  (never `[]`), link walks get every stored name, and the scope is not
  registered for refresh or watch. `RequestScope.workspace` owns checkouts: the
  definition's directory, else the first root, the configured directory or CWD.
- Two roots resolving to the **same** definition (a repo root and a subdirectory,
  two worktrees on identical branches) are one scope, not an ambiguity.
- Resolution runs per request and is not cached: a branch switch or an edited
  `indexed.toml` must be visible on the next call. The file is small and
  `load_selection` reads it in one go.
- A client that does not advertise the roots capability is not asked at all;
  the request falls through to `INDEXED_WORKSPACE`, then the working-directory
  definition, then the global store — the capability check short-circuits, so a
  roots-less host still resolves instantly. A client that advertises it but
  stays silent is bounded by the timeout above, once. Neither becomes a
  protocol error or a pending request.
- `--workspace` is read before the protocol — it is an instruction, not a
  default. `INDEXED_WORKSPACE` is read after it, so a roots-less host resolves
  the repository the installer wrote into its entry without asking the client
  anything, while a client that answers roots keeps its per-request scope.

A definition always pins the **global** store (workspace-selection, precedence
row 1), so `RequestScope.collections_path` is
`get_collections_path(get_global_root())` — never the server process's local
mode. The server's startup `CliContext` keeps its one remaining job (the
watcher's root) and is no longer consulted for scope.

## Errors (documented envelopes)

All three subclass `MCPScopeError(IndexedError)`, so the existing boundary
(`mcp_error_envelope`) returns `{"error": <message>, "type": <ClassName>}` and
the resource boundary envelopes them like every other failure:

| Type | When |
|---|---|
| `NoRequestScopeError` | a configured path that is not a directory; a root that does not exist when the answer would be the global store; a `workspace` argument matching no definition; an advertised, unanswered `roots/list` that would reach the global store |
| `AmbiguousRequestScopeError` | the presented roots resolve to more than one `indexed.toml` |
| `CollectionOutsideScopeError` | an explicit collection name is outside the request's selection, or is not a collection name |

Messages name the sources that were consulted, the definitions found (or the
configured path), and the remedy: add
`"INDEXED_WORKSPACE": "<repo>"` to the server's env, start it with
`indexed mcp run --workspace <repo>`, or commit an `indexed.toml` at the
repository root. Every one is an error, never an empty success: an agent must be
able to tell "nothing matched" from "you may not see". An unanswered `roots/list`
is given up on within about a second, never a pending call.

## Where the scope is applied

| Surface | Behaviour |
|---|---|
| `search` | declares the request's scope per source (`declare_sources`, #340) and builds per-collection search configs in definition order — the store is never enumerated unfiltered; a selected collection the store cannot serve is named `missing`/`unusable` in `sources`, never silently widened or dropped |
| `search_collection(name)` | `name` outside the selection → `CollectionOutsideScopeError`; inside → unchanged (a listed-but-gone name reaches the store and is reported as unusable/missing) |
| `resource://collections` | the selection's answering names, definition order, plus the same `sources` declarations |
| `resource://collections/status` | the selection's statuses, definition order, plus `sources` |
| `resource://collection/{name}` | out of scope → `CollectionOutsideScopeError`; inside → unchanged |

Tools and resources are async because the MCP session requests roots asynchronously.
FastMCP runs async tools on the server loop, and the scope lookup is the only
awaited call before the existing synchronous engine work. Search execution stays
sync — it is CPU/IO-bound engine work, not I/O the loop can overlap.

Resolution is lenient about a *store* problem and strict about a *file* problem:
`load_selection(..., strict=False)` records an entry the store can no longer serve
as `UnresolvedEntry` (so a search can name it per source, #340), while an
unreadable or invalid definition still raises `WorkspaceSelectionError` — which
the tool and resource boundaries envelope with its own type.

## Divergence from the CLI, on purpose

Without a definition MCP and CLI both read every collection (product R4). Under
one, an explicit name outside the selection is an error over MCP and a warning
on the CLI (product R5): the server is one process for many repositories.

## Module boundaries

`mcp/scope.py` is a presentation-layer module: it may import `config`
(`workspace_selection`, `collections_registry`, `storage`) and `cli.errors`; it
imports neither `core` nor `cli` at module top. `tools.py` and `resources.py`
call it once per request; `config.py` keeps its config/lifespan helpers.
