---
type: feature-product
feature: init-setup
sibling: tech.md
parent: ../../product.md
updated: 2026-12-27
---

# Feature: Init Setup and Global Default — Product

**Plan:** [plan.md](plan.md) · builds on [project-init](../project-init/product.md) and
[mcp-request-scope](../mcp-request-scope/product.md).

## Problem

The MCP server refuses to search from a folder without `indexed.toml`
(`NoRequestScopeError`). Writing that file is only offered for one source, the repository's
own files.

## Requirements

- **R1 — No file, whole global store.** A request that no `indexed.toml` places searches
  every collection in `~/.indexed`, on CLI, MCP and LSP. Explicit local mode (`--local`, a
  `./.indexed/config.toml`) stays as it is on CLI and LSP.
- **R2 — A file scopes as before.** Selection, out-of-scope refusal, ambiguous roots and
  unresolved entries are unchanged. A malformed file or unsupported version is an error.
  A `--workspace` or `INDEXED_WORKSPACE` path that is not a directory, a client root
  that does not exist are errors, and MCP never widens past an `indexed.toml` that is
  a directory or a broken link.
  A `--workspace` folder without a file never outranks a client root that has one.
- **R3 — The result says so.** A search answered by the fallback carries
  `scope: {"kind": "global_store", ...}`, so an agent can tell.
- **R4 — Init sets a repository up.** On a terminal with no applicable file, `indexed init`
  lets the user pick existing global collections and declare any number of new sources,
  writes one `version = 2` file, and builds it.
- **R5 — Create offers the same.** After `indexed index create` where no file applies, a
  terminal run offers that setup with the new collection preselected. Default no.
- **R6 — Never block or leak.** No prompt without a terminal, in CI, or under `--json`,
  `--output json` or `--simple-output`. No credential is ever written to the file. Declared
  hosts pass the existing trust gate. An existing file is never edited.
- **R7 — The model downloads when needed.** `init` and every call that embeds fetch the
  local model if it is missing, into the same cache they later read, and say so.
- **R8 — `-c` repeats**, scoping a search like a file without one.

## Decisions

- **2026-12-27 — MCP falls back to the global store.** The owner's request. It supersedes
  mcp-request-scope R4/R5 for requests that no file places: such a client can read every
  global collection, including other projects'. Repositories with a file keep the boundary.

## Non-goals

Editing an existing `indexed.toml`; search output redesign; session-nudge hooks, which
stay silent without a file.
