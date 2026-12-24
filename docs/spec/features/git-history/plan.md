---
type: feature-plan
feature: git-history
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: Git History — Implementation Plan

Three slices, one pull request each, in order. Each is usable when merged and fits the
size gate (`scripts/check_sizes.py`); a slice that exceeds it is split, not exempted.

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
references, with the commit named on every hit. Unblocks #148's history edges.

**Requirements:** R1, R2, R3, R5, R6, R7, R8, R11

**Files:** `connectors/git/`, `utils/references.py`, `utils/git_meta.py`,
`core/v2/ingestion.py`, `core/v2/retrieval.py`, `core/engine.py`, `protocols/`,
`connectors/registry.py`, `cli/`, `mcp/formatting.py`, `eval/connector_suite.py`

**Dependencies:** —

**Test scenarios:** link fields survive create, reload and update; rename, deletion, merge;
branch switch, detached HEAD, rebase, deleted ref, failing git (collection unchanged);
merged side branch and a commit dated 1970; shallow clone, `fetch --depth` in a full clone,
unshallow; partial clone with no fetch; a signed commit with `gpg.program` set runs
nothing; a credentialed remote URL is not stored; a kill between swap and state; a
converter version bump rewrites metadata; `_document_hash` unchanged for other sources;
hits carry subject, author, date and sha; `update` and `inspect` report coverage.

**Verification:** `uv run pytest tests/unit/indexed/connectors/git tests/unit/indexed/eval`;
on this repository a search for a known fix returns its commit.

### git-history/2 — Bounded diffs

**Goal:** patch text becomes searchable evidence.

**Requirements:** R4, R7, R11

**Files:** `connectors/git/`, `utils/provenance.py`, `core/v2/retrieval.py`

**Dependencies:** git-history/1

**Test scenarios:** each limit and omission reason, visible in text and results; excluded
and binary files leave no content, also after `.env` is renamed; configured textconv and
external diff never run; missing blobs cause no fetch; no chunk exceeds 200 tokens;
removed lines of a deleted file are found.

**Verification:** tests above, plus a record on this repository of chunk count, index
size, create time, and retrieval-eval ranks of current-file hits with and without the
history collection in scope. A drop goes to the owner before merge.

### git-history/3 — Open the revision

**Goal:** links, availability, `expand` and freshness across CLI and MCP.

**Requirements:** R8, R9, R10

**Files:** `connectors/git/`, `utils/git_meta.py`, `utils/freshness.py`,
`core/v2/retrieval.py`, `core/v2/services/`, `core/engine.py`, `core/expand.py`,
`protocols/results.py`, `mcp/formatting.py`, `cli/`

**Dependencies:** git-history/1

**Test scenarios:** pushed, local-only, and pushed after indexing; unknown forge; pruned
commit and moved repository; no current-file line span; `expand` keeps `revision`;
freshness `fresh`, `stale`, `unknown` with several refs.

**Verification:** #355's acceptance walk: query, commit and diff, open the link and
`git show`. Contract test on the search payload schema.
