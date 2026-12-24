---
type: feature-plan
feature: git-history
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: Git History — Implementation Plan

Three slices, one pull request each, in order. Each is usable when merged and fits the
size gate (`scripts/check_sizes.py`).

**Parent:** [../../plan.md](../../plan.md) · **Requirements:** [product.md](product.md) ·
**Architecture:** [tech.md](tech.md)

**Feature gate:** starts when the design is approved; no upstream feature.

## Requirements Trace

| ID | Units |
|---|---|
| R1, R2, R3, R5, R6 | git-history/1 |
| R4 | git-history/2 |
| R7, R11 | git-history/1, git-history/2 |
| R8 | git-history/1, git-history/3 |
| R9, R10 | git-history/3 |

## Constraints

- Tests use real temporary repositories; no network.
- Each unit: `uv run pytest`, `uv run ty check`, `uv run ruff check`, coverage above 85%,
  `scripts/check_imports.py`, the matching public docs note, and the spec in the same change.

### git-history/1 — Search commits

**Goal:** `index create git` and `index update` over messages, authors, changed paths and
references. Unblocks #148's history edges.

**Requirements:** R1, R2, R3, R5, R6, R7, R8, R11

**Files:** `connectors/git/`, `utils/references.py`, `utils/git_meta.py`, `core/v2/ingestion.py`,
`connectors/registry.py`, `protocols/`, `cli/`

**Dependencies:** —

**Test scenarios:** link fields survive create, reload and update; rename, deletion, merge;
branch switch, detached HEAD, rebase, deleted ref, failing git (collection unchanged),
shallow clone, shallower reclone, unshallow; a credentialed remote URL is not stored;
a converter version bump rewrites metadata; `_document_hash` unchanged for other sources.

**Verification:** `uv run pytest tests/unit/indexed/connectors/git`; on this repository a
search for a known fix returns its commit.

### git-history/2 — Bounded diffs

**Goal:** patch text becomes searchable evidence.

**Requirements:** R4, R7, R11

**Files:** `connectors/git/`

**Dependencies:** git-history/1

**Test scenarios:** each limit and omission reason; excluded and binary files leave no
content; configured textconv and external diff never run; removed lines of a deleted
file are found.

**Verification:** tests above, plus a record on this repository of chunk count, index
size, create time, and retrieval-eval ranks of current-file hits with and without the
history collection in scope. A drop goes to the owner before merge.

### git-history/3 — Open the revision

**Goal:** `revision`, links, availability and freshness across CLI and MCP.

**Requirements:** R8, R9, R10

**Files:** `utils/git_meta.py`, `utils/freshness.py`, `protocols/results.py`, `mcp/formatting.py`, `cli/`

**Dependencies:** git-history/2

**Test scenarios:** pushed and local-only commits; unknown forge; pruned commit and moved
repository; no current-file line span; freshness `fresh`, `stale`, `unknown`.

**Verification:** #355's acceptance walk: query, commit and diff, open the link and
`git show`. Contract test on the search payload schema.
