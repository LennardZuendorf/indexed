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

**Feature gate:** open (design approved 2026-12-24); no upstream feature.

## Requirements Trace

| ID | Units |
|---|---|
| R1, R2, R3, R5, R6 | git-history/1 |
| R4 | git-history/2 |
| R7 | git-history/1, git-history/2 |
| R11 | git-history/1, git-history/2, git-history/3 |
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
converter version bump rewrites metadata, also with retained commits absent; a ref moving
with nothing to add or delete updates tips and counts; `_document_hash` unchanged for other sources;
hits carry subject, author, date and sha; `update` and `inspect` report coverage.

**Verification:** `uv run pytest tests/unit/indexed/connectors/git tests/unit/indexed/eval`;
on this repository a search for a known fix returns its commit.

**Interfaces:**

- Produces `utils/references.extract_references(subject, body) -> list[Reference]`.
- Produces in `protocols/`: `Reference`, `ChangedPath`, `CommitLinks`, `CommitRevision`, and
  `ConnectorRun.stage_state: Callable[[str], None] | None = None` (last field, defaulted).
- Produces in `connectors/git/`: `GitConfig(path, refs, max_commits=1000, since)`,
  `run_git(repo, *args, stdin=None) -> bytes`, `GitState.load(dir)` / `write(dir)`,
  `select(repo, config, state) -> Selection(new, deletions, retained, cut, tips, shallow)`,
  `GitDocumentConverter.convert(commit)`.
- `include_diffs` and `excludePatterns` arrive with git-history/2, not here: no accepted
  option without a consumer.

**Steps** (each: failing test first, run it, implement, pass, commit citing git-history/1):

- [ ] **References.** `tests/unit/indexed/utils/test_references.py`: one case per kind and
      per field, closing keywords, `o/r#12` not also read as `#12`, a URL's `#` anchor not
      read as a number. Then `utils/references.py` and the types in `protocols/`.
- [ ] **Git runner.** `connectors/git/test_runner.py` over temporary repositories: signed
      commit with `gpg.program` runs nothing, a partial clone fetches nothing, replace refs
      ignored, timeout raises. Then `run_git` with the flags and environment in tech.md.
- [ ] **Selection.** `test_selection.py`: create bound and `cut`, `since`, merged side
      branch, 1970 date, rebase, rewrite below the window, deleted ref raises, detached
      HEAD, shallow, `fetch --depth`, unshallow. Then `select` and `GitState`. Include two diverged refs with one tip
      outside `maxCommits`: an update with no new commits adds nothing.
- [ ] **Documents.** `test_converter.py`: chunk order and metadata, every chunk at most 200
      tokens with a huge body and 1000 paths, a 400-path commit that states what is not
      searchable, rename, deletion, merge, boundary commit, no
      email or credential leak in `repository`. Then the reader and converter.
- [ ] **Engine.** `core/v2/test_ingestion.py`: fingerprint changes the hash, documents
      without one hash as before, `stage_state` runs before the swap and on the no-change
      path, a kill between swap and `post_run` leaves correct state. Then `ingestion.py`.
- [ ] **Connector and CLI.** `test_connector.py`: `from_config`, `from_manifest` replays
      every reader key, create then update end to end. Then register `git` in
      `connectors/registry.py` and `protocols/models.py`, config in `cli/composition.py`,
      and `index create git` (`_create_schema.py`, `_create_commands.py`,
      `_create_options.py`).
- [ ] **Results and coverage.** Tests for `revision` on every hit, the subject as
      `document_label`, unchanged payloads for other sources, and coverage counts in
      `update` and `inspect`. Then `core/v2/retrieval.py`, `mcp/formatting.py`,
      `search_render.py`, `core/engine.py`.
- [ ] **Eval and docs.** A git fixture built at test time, `git` in
      `eval/connector_suite.SOURCES` with dev and holdout cases, answerable and not; README
      and public docs note; spec notes under `tech/connectors/` and `tech/core/`.
- [ ] **Gate.** `uv run pytest`, `uv run ty check`, `uv run ruff check`,
      `scripts/check_imports.py`, `scripts/check_sizes.py --baseline-ref origin/main`,
      then the search on this repository.

### git-history/2 — Bounded diffs

**Goal:** patch text becomes searchable evidence.

**Requirements:** R4, R7, R11

**Files:** `connectors/git/`, `utils/provenance.py`, `core/v2/retrieval.py`

**Dependencies:** git-history/1

**Test scenarios:** each limit and omission reason, visible in text and results; excluded
and binary files leave no content, also after `.env` is renamed, and in later commits that
edit or delete the renamed file; configured textconv and
external diff never run; missing blobs cause no fetch; no chunk exceeds 200 tokens;
removed lines of a deleted file are found.

**Verification:** tests above, plus a record on this repository of chunk count, index
size, create time, and retrieval-eval ranks of current-file hits with and without the
history collection in scope. A drop goes to the owner before merge.

### git-history/3 — Open the revision

**Goal:** links, availability, `expand` and freshness across CLI and MCP.

**Requirements:** R8, R9, R10, R11

**Files:** `connectors/git/`, `utils/git_meta.py`, `utils/freshness.py`,
`core/v2/retrieval.py`, `core/v2/services/`, `core/engine.py`, `core/expand.py`,
`protocols/results.py`, `mcp/formatting.py`, `cli/`

**Dependencies:** git-history/1

**Test scenarios:** pushed, local-only, and pushed after indexing; unknown forge; pruned
commit and moved repository; no current-file line span; `expand` keeps `revision`;
freshness `fresh`, `stale`, `unknown` with several refs; a pruned commit in a partial clone
causes no fetch.

**Verification:** #355's acceptance walk: query, commit and diff, open the link and
`git show`. Contract test on the search payload schema.
