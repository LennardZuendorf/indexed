---
type: feature-plan
feature: init-setup
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-27
---

# Feature: Init Setup and Global Default — Plan

**Requirements:** [product.md](product.md). Base branch: `claude/cli-experience`.
Test first, one commit per unit, `task check` before each push.

- [x] **init-setup/1 — MCP fallback (R1, R2).** `mcp/scope.py`: `RequestScope.selection`
  becomes optional and the scope carries its own workspace directory (first root, else the
  flag or env directory, else cwd) for checkout ownership. No definition (flag or env
  directory without one, indexed's own bundled file) yields a whole-store scope on the
  global collections path. Fall back only when roots were answered or the client has no
  roots capability: an advertised `roots/list` that fails or times out stays an error. A
  non-directory flag or env path, or a tool `workspace` argument matching no definition,
  stays an error. Status and links get `None`, never an empty list.
  `startup_scope`, `watch_definitions` and `require_in_scope` handle it; it never registers
  for refresh or watch. Callers in `mcp/tools.py`, `resources.py`, `trail.py`, `links.py`
  read it. Tool docstrings change. Tests that assert `NoRequestScopeError` change.
- [x] **init-setup/2 — Scope note (R3).** Optional `scope` key in `indexed.search/1`
  (`mcp/formatting.py`), MCP and CLI `--json`, only on fallback to the global store; one
  line in the CLI text view. `docs/reference/search-output.md`.
- [x] **init-setup/3 — Model download (R7).** `core/model_cache.py` honours
  `XDG_CACHE_HOME`, `HUGGINGFACE_HUB_CACHE`, `~` and `$VARS` like
  `huggingface_hub`; one stderr notice before a first download.
  Offline variables still fail as today.
- [x] **init-setup/4 — Setup flow (R4, R6).** New `cli/init_setup.py`: checkbox of global
  collections (`use`; skipped on an empty store, may select none), a repeat loop for
  sources with its own prompts for the `indexed.toml` keys (`path` relative and inside the
  repository; quoted table names where needed), review, then one exclusive create validated
  by the parser before writing. Nothing chosen writes nothing. Offered only when the
  resolved store is the global one, so a local store or legacy pointer is never stranded. Building stays
  `build_sources`. `--write-definition` is unchanged. Git root, or outside Git the current
  folder, never `$HOME` or above.
- [x] **init-setup/5 — Offer after create (R5, R6).** Hook at the end of
  `execute_create_command`, after its config overlay is released; a cancel or
  failed build there does not fail the create or drop the wizard's rerun line. Calls unit 4 with the new collection preselected (checkbox
  gains a default). Skipped for `--local` and for builds `init` runs.
- [ ] **init-setup/6 — Specs and docs.** Amend mcp-request-scope R4/R5 and tech,
  workspace-selection non-goals, project-init R9, `tech/app/app-mcp-server.md`, README or
  `docs/*.md` after the rebase, `skills/index-create/SKILL.md`; a lesson.
- [x] **init-setup/7 — Repeatable `-c` (R8).** `index search` takes `-c` more than once:
  those names, de-duplicated, in order; an unknown one fails; no `scope` note for two or
  more. `docs/reference/search-output.md`.

## Review focus

Malformed file on every path; two roots with different files; a `.git`-less folder; no
prompt under `--output json`; secrets never reach the file; stdio stays clean.
