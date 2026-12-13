---
type: feature-tech
feature: mcp-request-scope
sibling: product.md
parent: ../../tech.md
updated: 2026-12-13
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
| 5 | `NoRequestScopeError` | — |

Rows 1 and 3 are **authoritative once reached**: a configured path that carries
no definition is an error naming that path, not a fall-through to a different
repository. Row 2 wins over row 3 whenever the client answers: scope is a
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

### An installation is never a workspace

A definition found inside an *installation tree* is refused by every source —
roots, `CLAUDE_PLUGIN_ROOT`, `INDEXED_WORKSPACE`, the CWD fallback — so it can
never become a request's scope:

| Tree | Why it holds an `indexed.toml` |
|---|---|
| the running package dir (`<site-packages>/indexed`, `<repo>/src/indexed`) | it is the package |
| `CLAUDE_PLUGIN_ROOT` | the plugin directory the host launched this server from |
| `<host dir>/plugins/{cache,marketplaces}` | `claude plugin install` clones the marketplace, and this plugin's `source` is the repository root, so the bundle is a full copy of this repo — `indexed.toml` included |

The reported failure: a clean-`HOME` install, a client that does not answer
`roots/list`, and a server started in the plugin cache resolved the *bundle's*
definition and answered every question from indexed's own twelve documents —
`['wiki', 'issues', 'code']`. Nothing failed and the payload was valid, which is
the #397 class again: a plausible answer about the wrong corpus costs more than
a refusal. The guard is the invariant; the plugin's entry also names the client's
project (`INDEXED_WORKSPACE=${CLAUDE_PROJECT_DIR}`, substituted by Claude Code
2.1.283 — verified, and a host that leaves the literal behind now fails at the
`is_dir` check instead of resolving it against the CWD), and the bundle still
carries this repo's `indexed.toml`, which is now harmless.

Recognition is by location, not by content: `installation_trees()` reports the
package directory, the plugin root, and the host's plugin install dirs;
`installation_root()` also reads the `<dot>/plugins/{cache,marketplaces}` shape
off the path itself, so a roots-less `uvx indexed-sh mcp run` started in a cache
with *no host environment at all* is still recognised. Content markers
(`.claude-plugin/plugin.json`, a `pyproject.toml` naming `indexed-sh`) were
rejected as the test: indexed's own repository is both a plugin bundle and the
place Lennard works, and refusing its definition would take the MCP server away
from the repository it was written for. A checkout keeps working because its
definition sits at the repository root, outside the package directory.

The refusal is not a silent skip: the definition and the tree it belongs to are
named in the `NoRequestScopeError` (`Refused: '<path>' sits inside the indexed
installation at '<tree>' …`), and on the CLI — used by a human who chose that
directory — the file is still honoured.

### The roots call is bounded

`ctx.list_roots()` is wrapped in `asyncio.wait_for(...)` with
`ROOTS_TIMEOUT_SECONDS` (0.75 s), and is skipped entirely when the client did
not advertise the roots capability at initialize. In 0.3.0 a client that
advertised roots and never replied left the tool call pending forever: the
user could not even report the failure. "Did not answer" and "answered, but no root carries a definition" both fall
through to rows 3–4; only an answered list with at least one definition decides
the scope at row 2 (and more than one distinct definition is the #345
ambiguity error).

## Resolution (`src/indexed/mcp/scope.py`)

```
--workspace       → find_definition → 0 → NoRequestScopeError naming the path
roots (answered)  → (find_definition per root) → distinct definitions
                     0 distinct  → continue (the protocol could not name a scope)
                     >1 distinct → AmbiguousRequestScopeError
                     1 distinct  → that definition
INDEXED_WORKSPACE → find_definition → 0 → NoRequestScopeError naming the path
roots (silent)    → falls through to INDEXED_WORKSPACE, then CWD
CWD               → find_definition → 0 → NoRequestScopeError
1 definition      → WorkspaceSelection via load_selection (same resolver as CLI/LSP)
```

- `find_definition` is the workspace-selection discovery: nearest
  `indexed.toml` at or above the root, stopping before `$HOME`. Same rule for
  CLI, LSP and MCP — the parity requirement is one fixture, three surfaces.
  A definition inside an installation tree is refused on every source (see
  above); that check is MCP-only, so the CLI keeps honouring a definition in a
  directory its user named.
- Roots that resolve to **no** definition contribute nothing and never widen a
  request to the whole store. A root set with exactly one definition is scoped
  to it even if another root (a scratch directory, a tool cache) has none.
- Two roots resolving to the **same** definition (a repo root and a subdirectory,
  two worktrees on identical branches) are one scope, not an ambiguity.
- Resolution runs per request and is not cached: a branch switch or an edited
  `indexed.toml` must be visible on the next call. The file is small and
  `load_selection` reads it in one go.
- A client that does not advertise the roots capability is not asked at all;
  the request falls through to `INDEXED_WORKSPACE`, then the working-directory
  definition, then the named error — the capability check short-circuits, so a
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
| `NoRequestScopeError` | no flag, the client did not answer roots or its roots carry no definition, no env, and the CWD has no definition; or a configured path (flag or env) with no `indexed.toml` |
| `AmbiguousRequestScopeError` | the presented roots resolve to more than one `indexed.toml` |
| `CollectionOutsideScopeError` | an explicit collection name is outside the request's selection |

Messages name the sources that were consulted, the definitions found (or the
configured path that has none), and the remedy: add
`"INDEXED_WORKSPACE": "<repo>"` to the server's env, start it with
`indexed mcp run --workspace <repo>`, or commit an `indexed.toml` at the
repository root. Every one is an error, never an empty success: an agent must be
able to tell "nothing matched" from "you may not see". The no-source envelope
arrives in about a second, never as a pending call.

## Where the scope is applied

| Surface | Behaviour |
|---|---|
| `search` | declares the request's scope per source (`declare_sources`, #340) and builds per-collection search configs in definition order — the store is never enumerated unfiltered; a selected collection the store cannot serve is named `missing`/`unusable` in `sources`, never silently widened or dropped |
| `search_collection(name)` | `name` outside the selection → `CollectionOutsideScopeError`; inside → unchanged (a listed-but-gone name reaches the store and is reported as unusable/missing) |
| `resource://collections` | the selection's answering names, definition order, plus the same `sources` declarations |
| `resource://collections/status` | the selection's statuses, definition order, plus `sources` |
| `resource://collection/{name}` | out of scope → `CollectionOutsideScopeError`; inside → unchanged |

Tools and resources become `async def` because `ctx.list_roots()` is a coroutine;
FastMCP runs async tools on the server loop, and the scope lookup is the only
awaited call before the existing synchronous engine work. Search execution stays
sync — it is CPU/IO-bound engine work, not I/O the loop can overlap.

Resolution is lenient about a *store* problem and strict about a *file* problem:
`load_selection(..., strict=False)` records an entry the store can no longer serve
as `UnresolvedEntry` (so a search can name it per source, #340), while an
unreadable or invalid definition still raises `WorkspaceSelectionError` — which
the tool and resource boundaries envelope with its own type.

## Divergence from the CLI, on purpose

The CLI's absence-of-definition rule ("every collection", workspace-selection
R4) and its explicit-`--collection`-wins rule (R5) are user-at-the-keyboard
affordances: one user, one process, one store. The MCP server is one process for
many unrelated repositories, so both become errors (product R5). Parity is
asserted on a repository that has a definition — the case every surface must
agree on.

## Module boundaries

`mcp/scope.py` is a presentation-layer module: it may import `config`
(`workspace_selection`, `collections_registry`, `storage`) and `cli.errors`; it
imports neither `core` nor `cli` at module top. `tools.py` and `resources.py`
call it once per request; `config.py` keeps its config/lifespan helpers.
