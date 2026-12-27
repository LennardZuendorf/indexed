---
type: feature-plan
feature: background-refresh
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: Background Refresh — Implementation Plan

**Parent:** [../../plan.md](../../plan.md)
**Requirements:** [product.md](product.md)
**Architecture:** [tech.md](tech.md)

**Goal:** a running server keeps remote collections current and results state their age.
Unit 1 reports age, unit 2 makes an unattended update safe, unit 3 schedules it, unit 4 adds
the per-source interval, unit 5 proves it end to end.

**Feature gate:** none to start: only code already on `main` is consumed (project-init's
`version = 2` parsing included). project-init is DONE, so `indexed init` builds the sources of
a fresh clone. All units are built. D1–D9 are decided. The feature stays open until the
live-tenant checks of [tech.md](tech.md#per-connector) are made.

## Global Constraints

- `uv run` from the project root; `ruff check`, `ruff format --check`, `ty check` clean;
  coverage above 85%; full suite before any push.
- Python 3.14 (unit 13 raises the floor). No heavy import at module top. `scripts/check_imports.py` passes:
  `core` never imports `connectors`; `utils` never imports up.
- Test first. One commit per step group: `type(scope): subject`, at most 50 characters,
  authored as CLAUDE.md § Commit authorship says.

## Review Focus

- A source with one permanently unreadable page, or a query whose total overcounts and ends
  on an empty page: strict mode fails every refresh. Expected: the old index stays, the error
  names the item or the query.
- A refresh killed between the two renames: the next search recovers the collection.
- A collection last written by an older release, without a parseable `updatedTime`:
  `refreshed_at` is omitted, never an error.
- A Jira or Confluence query with no matching change: storage files stay byte-identical.
- Searches that never pause must not keep a publication waiting for ever.
- A repository that commits `.indexed/config.toml`, `.env` or `.indexed/.env` enabling
  refresh: nothing is refreshed.

## Requirements Trace

| ID | Requirement | Units |
|---|---|---|
| R1 | [Opt-in](product.md#requirement-opt-in-r1) | background-refresh/3 |
| R2 | [Interval per source](product.md#requirement-interval-per-source-r2) | background-refresh/3, /4 |
| R3 | [What is refreshed](product.md#requirement-what-is-refreshed-r3) | background-refresh/3 |
| R4 | [One writer](product.md#requirement-one-writer-r4) | background-refresh/3 |
| R5 | [Incremental only](product.md#requirement-incremental-only-r5) | background-refresh/2, /3 |
| R6 | [Failure keeps the old index](product.md#requirement-failure-keeps-the-old-index-r6) | background-refresh/2, /3 |
| R7 | [Search never waits](product.md#requirement-search-never-waits-r7) | background-refresh/2, /3 |
| R8 | [Results carry their age](product.md#requirement-results-carry-their-age-r8) | background-refresh/1 |
| R9 | [Deletions are mirrored](product.md#requirement-deletions-are-mirrored-r9) | background-refresh/6, /7, /8, /9, /10, /11 |
| R10 | [Only changes are processed](product.md#requirement-only-changes-are-processed-r10) | background-refresh/6, /7, /8, /9, /10, /12, /13 |

### background-refresh/1 — Results state their age

**Goal:** every answering source and every expand result carries `refreshed_at`. #494 is merged into this branch.

**Requirements:** R8

**Dependencies:** —

**Files:**

```
src/indexed/cli/search_sources.py      # declaration gains refreshed_at
src/indexed/cli/knowledge/commands/search.py    # --collection declares its source too
src/indexed/mcp/formatting.py          # _build_sources copies it
src/indexed/protocols/results.py       # SourceState, ExpandDocument: refreshed_at
src/indexed/core/expand.py             # document["refreshed_at"]
src/indexed/core/v2/services/expand_service.py  # fills it from the manifest
docs/spec/tech/app/app-search-result-contract.md
docs/reference/search-output.md
```

**Interfaces:**

- Consumes: `CollectionStatus.updated_time: str` (empty when unknown).
- Produces: `refreshed_at`, the `updatedTime` string unchanged, omitted when it is empty or
  `datetime.fromisoformat` rejects it, or when the value is not a non-empty `str`.
  The expand window type gains `refreshed_at: str | None = None`.

**Steps:**

- [x] Create `tests/unit/indexed/cli/test_search_sources.py`:
  `test_declaration_carries_refreshed_at` (status `updated_time="2026-12-01T10:00:00+00:00"`
  gives that value), `test_declaration_omits_empty_refreshed_at` and
  `test_declaration_omits_unparseable_refreshed_at`.
- [x] `test_cli_collection_flag_reports_refreshed_at`: `search --collection` with
  `--simple-output` carries it; `--collection` calls `declare_sources` with its status.
- [x] In the payload tests: `test_sources_record_has_refreshed_at` for an ok, an empty and a
  failed source that has a status; a `missing` source has no key.
- [x] In `tests/unit/indexed/core/v2/test_expand_service.py`:
  `test_expand_document_states_refreshed_at` equals the manifest `updatedTime`.
- [x] Run them, see them fail, implement, see them pass.
- [x] System check in `tests/integration/test_mcp_v2_out_of_process.py`: `search`,
  `search_collection` and `expand` return `refreshed_at`, with the shared worker on. Run with
  `INDEXED_REQUIRE_LIVE_MODEL=1`; without the model the test is skipped.
- [x] Update the contract doc and its example. Commit `feat(search): report source age`.

**Test scenarios:**

- CLI `search --simple-output` and MCP `search` give the same value.
- A source with no status (missing) carries no `refreshed_at`.

**Verification:** `uv run pytest -q tests/unit/indexed/cli tests/unit/indexed/mcp tests/unit/indexed/core tests/integration/test_mcp_v2_out_of_process.py`

### background-refresh/2 — Safe unattended update

**Goal:** an update can be trusted with nobody watching.

**Requirements:** R5, R6, R7

**Dependencies:** —

**Files:**

```
src/indexed/utils/strict_reads.py      # new
src/indexed/utils/batch.py
src/indexed/connectors/_incremental.py # incremental_blocker
src/indexed/connectors/jira/{connector,async_jira_cloud_reader,unified_jira_document_reader}.py
src/indexed/connectors/confluence/{connector,async_confluence_cloud_reader,confluence_document_reader}.py
src/indexed/connectors/outline/outline_document_reader.py
src/indexed/connectors/github/github_graphql_reader.py
src/indexed/core/v2/ingestion.py       # _update_one
src/indexed/utils/publish_lock.py      # new
src/indexed/core/v2/persist.py         # exclusive around the renames
src/indexed/core/{engine,recovery,runtime_search,collection_guard}.py
src/indexed/core/v2/{_common,loaded,retrieval}.py
src/indexed/lsp/backend.py                      # manifest and state reads
src/indexed/cli/knowledge/commands/{search,update_service}.py  # manifest reads
src/indexed/core/v2/services/          # status, inspect, expand reads
src/indexed/config/workspace_selection.py       # _available_names
```

**Interfaces:**

- Produces, in `indexed.utils.strict_reads`: `strict_reads() -> ContextManager[None]`,
  `strict_reads_enabled() -> bool`, `IncompleteReadError(RuntimeError)`, backed by a
  `ContextVar` so asyncio tasks inherit it. Default off. The service layer re-wraps the
  error, so callers report its message and do not catch it by type.
- Produces: `read_items_in_batches(..., strict: bool | None = None)`; `None` follows the context.
- Produces, in `indexed.utils.publish_lock` (a leaf, so `config` and `core` can use it):
  `publishing(collection_dir: Path) -> ContextManager[None]` (exclusive) and
  `reading(collection_dir: Path) -> ContextManager[None]` (shared). Two `flock` files per
  case-folded name, a gate and a data lock: a publisher takes both exclusively, gate first; a
  reader passes through the gate, takes the data lock shared and releases the gate. A nested
  read takes neither, tracked with `threading.local` (not a `ContextVar`, which
  `asyncio.to_thread` copies). Shared-to-exclusive upgrade raises. A reader that cannot create
  the lock files proceeds without them. On Windows both do nothing.
- Produces: `collection_guard(*paths, blocking: bool = True)`; busy raises `BlockingIOError`.
- Produces: `incremental_blocker(reader: Mapping[str, Any]) -> str | None`: `None` for
  `jira`, `jiraCloud`, `confluence`, `confluenceCloud`, `outline`, `github`; a one-line reason
  for `github` with `includePullRequests` or `project` (lifted by unit 10), a Confluence reader without
  `includeAttachments` (D6), and any other type.

**Steps:**

- [x] 2a strict reads, one test each, with a twin showing today's behaviour when off:
  skipped batch item; early empty page; Confluence Cloud comment failure; Outline body
  failure; Jira Cloud page failure; GitHub comment-page failure. Raise `IncompleteReadError`
  naming source and item. Check every reader `except` for further drops.
  Commit `feat(connectors): add strict reads`.
- [x] 2a attachments: per connector, a timeout, 429 and 5xx download and a failed listing
  raise when strict; 403, oversize and a parse error warn. Commit
  `fix(connectors): keep attachments on errors`.
- [x] 2a setting: tests that `includeAttachments` is in the reader details and replayed by
  `from_manifest` over a contrary config; for an older Jira manifest it follows `fields`.
  Commit `fix(connectors): replay attachment setting`.
- [x] 2a proof: `test_partial_read_publishes_nothing` drives a real reader with one failing
  item under `strict_reads()` through `update`; every collection file is unchanged.
- [x] 2b no rewrite. `test_unchanged_documents_do_not_rewrite_storage`: inode and bytes of
  `storage/*.json` unchanged, `updatedTime` advanced, `post_run` called; repeat with a
  document that has no chunks. A document is unchanged when its stored hash matches and it
  has ref-doc info or yields no nodes. If nothing changed or was deleted, set `updated_time`
  and `last_modified_document_time`, `_atomic_write` the manifest, run `post_run`, return.
  Commit `perf(core): skip unchanged index rewrites`.
- [x] 2c lock. Unit tests: two readers share; a publisher excludes readers and waits for
  them; four overlapping readers do not starve it; a killed holder frees it; a nested read
  behind a waiting publisher does not deadlock; another thread does not inherit the hold; a
  read-only store still reads.
- [x] 2c deadlock. `test_reader_does_not_wait_on_guard`: with a dead writer's staging
  directory and another process holding the guard, `status` returns at once; a publisher can
  still swap. Implement `blocking=False` and the recovery rules of tech.md fix 3.
- [x] 2c swap. A test hook pauses `replace_dir` between the renames, in a child process and
  in a thread of the same process. Start each call both before and during the pause: named
  and unnamed `status`, named and unnamed `search` (shared worker on and off, freshness on),
  MCP `search` through scope resolution, CLI selection, `search --changed-since`, `inspect`,
  `expand` and an LSP query. Each succeeds after the pause ends, with no `missing`,
  `unusable` or omitted source and no lost freshness verdict. Implement: `publishing` in
  `replace_dir`; `reading` around each presence check and file read; listings add `.trash-`
  names; the worker's caller releases before `runtime_transport.request`.
  Commit `fix(search): lock out index swaps`.
- [x] 2c stress: a system test searching in a loop while a second process makes 20 updates,
  each with changed content, shared worker on and off, with no collection error
  (`INDEXED_REQUIRE_LIVE_MODEL=1`).
- [x] 2c recovery: `test_kill_between_renames_recovers_on_next_search` (dead pid strands).
- [x] 2d capability: one case per type above. Commit `feat(connectors): flag incremental`.
- [x] Full gates: ruff, format, ty, `uv run pytest -q --cov=src`.

**Test scenarios:**

- Manual `index update` behaves as before when strict is off, except the unchanged case.
- Existing skip-and-continue tests of `read_items_in_batches` pass unchanged.

**Verification:** the tests named above plus the full suite.

### background-refresh/3 — Server refreshes

**Goal:** an opted-in server refreshes due collections.

**Requirements:** R1, R2, R3, R4, R5, R6, R7

**Dependencies:** background-refresh/6

**Files:**

```
src/indexed/core/refresh_state.py               # new: due, backoff, sidecar
src/indexed/mcp/{refresh,refresh_worker}.py     # new: scheduler, worker
src/indexed/mcp/{server,scope,resources}.py
src/indexed/core/facade_config.py
src/indexed/cli/knowledge/commands/{inspect,remove}.py
```

**Interfaces:**

- Produces: `is_due(now, updated_time, interval_s, state) -> bool`;
  `next_delay(interval_s, failures) -> float` = `min(interval_s * 2**failures, 86400)`.
- Worker: `python -m indexed.mcp.refresh_worker --collections-path P --name N --interval S`;
  exit 0 refreshed, 3 not due or busy, 4 cannot be refreshed as it is, 1 failed.

**Steps:**

- [x] 3a state and policy: tests with a fake clock for due, backoff, reset on newer
  `updatedTime`, changed `createdTime`, redacted one-line error.
- [x] 3b worker: skips a collection without usable state (`engine.has_sync_state`) and reports why;
  `collection_guard(blocking=False)`, re-check due inside it, record the attempt
  first, `strict_reads()`, own 30-minute deadline, defer terminate while publishing; skips
  managed checkout collections. Tests with two real processes: one fetch.
- [x] 3c gate: `refresh_enabled`, `refresh_interval` from global config and the pre-`.env`
  environment. Test: committed local config and `.env` cannot enable it.
- [x] 3d scheduler: scope registry, one worker at a time, off on Windows. Gate off imports
  nothing and starts nothing.
- [x] 3e reporting: `refresh` block in `inspect` and status resources; `index remove` deletes
  the sidecar.
- [x] Out-of-process stdio test over the `eval/connectors/` corpus
  (`tests/integration/test_refresh_processes.py`): edit, delete, revoke, recover.

**Test scenarios:**

- A borrowed `use` collection refreshes; a blocked one says why; search never waits.

**Verification:** the tests above plus the full suite.

### background-refresh/4 — Per-source interval

**Goal:** `refresh` in `[sources.<name>]` sets the pace.

**Requirements:** R2

**Dependencies:** background-refresh/3

**Files:**

```
src/indexed/config/source_declarations.py
```

**Interfaces:**

- Produces: `SourceDeclaration.refresh: int | Literal["off"] | None`, seconds.

**Test scenarios:**

- `"30m"`, `"6h"`, `"off"` parse; under 5 minutes and on `files` are refused; `init` never
  treats a changed `refresh` as a changed source.

**Verification:** `uv run pytest -q tests/unit/indexed/config`

### background-refresh/5 — Docs and acceptance

**Goal:** documented, and proven from a fresh clone and the wheel.

**Requirements:** R1, R2, R3, R4, R5, R6, R7, R8, R9, R10

**Dependencies:** background-refresh/3, /4, /7, /8, /9, /10, /11, /12

**Files:**

```
README.md, docs/spec/features/background-refresh/
```

**Test scenarios:**

- Two servers, one store: edit and delete a ticket and a page; both follow within one interval.

**Verification:** that run, recorded in the pull request.

### background-refresh/6 — Partial sync contract

**Goal:** core can update any connector from a listing, with safe deletions.

**Requirements:** R9, R10

**Dependencies:** —

**Files:**

```
src/indexed/core/v2/sync.py                     # new: plan_sync, guard, state file
src/indexed/protocols/                          # Listing, SyncPlan, ConnectorRun.sync
src/indexed/core/v2/ingestion.py                # known ids, deletions, guard, metadata change
src/indexed/utils/batch.py                      # follow the cursor; totals never end a listing
src/indexed/core/engine.py, cli/knowledge/commands/update*.py   # --allow-deletions
```

**Interfaces:**

- Produces: `plan_sync(listing: Listing, state: Mapping[str, str], known: set[str]) ->
  tuple[list[str], list[str]]` (fetch, candidates); `confirm_gone(ids) -> set[str]` on the
  connector (guard runs first; it also takes `absent_since`); `UnsafeDeletionError(CoreV2Error)`; `update(..., allow_deletions: bool = False)`;
  `sync_state.json` written into the staging directory before the swap.

**Steps:**

- [x] `plan_sync`: new, missing state, token differs, unsure never a candidate.
- [x] Core with a fake connector: only confirmed candidates are deleted; a collection built by
  today's code fetches once and embeds nothing unchanged.
- [x] Guard: empty listing; a whole container gone; 11 of 20 refused, 10 of 20 allowed;
  19 unguarded; `--allow-deletions` passes.
- [x] Listing: total too low or missing with more pages; a listing that raises changes no file.
- [x] Equal text with changed metadata is published.
- [x] State: written by `create` and on the no-change path, holds the listing's token.

**Test scenarios:**

- Files keep their change tracker and no guard.

**Verification:** `uv run pytest -q tests/unit/indexed/core tests/unit/indexed/connectors`

### background-refresh/7 — Jira partial sync

**Goal:** Jira Cloud and Server list, fetch changed, delete gone.

**Requirements:** R9, R10

**Dependencies:** background-refresh/6

**Files:**

```
src/indexed/connectors/jira/
```

**Interfaces:**

- Consumes: unit 6. Produces: `list_issues() -> Listing`, `confirm_gone`, identity check;
  readers take `only_keys`, fetched with `issue/bulkfetch` (Cloud) or split batches (Server).

**Test scenarios:**

- Deleted, moved (returned under a new key), left-the-query, edited, unchanged; anonymous
  answer deletes nothing; an
  item edited or deleted between pages is kept or skipped; comments past the first batch.
  A stored query with `ORDER BY` still lists. Cutoff code is removed.

**Verification:** connector tests and the mocked wire in `eval/connectors/`.

### background-refresh/8 — Confluence partial sync

**Goal:** the same for pages, comments included.

**Requirements:** R9, R10

**Dependencies:** background-refresh/6

**Files:**

```
src/indexed/connectors/confluence/
```

**Test scenarios:**

- Deleted, trashed, moved out of the query; comment or attachment added, edited or removed;
  parent renamed; nested reply on Cloud and Server; lagging search index; anonymous user
  type; more than one batch of each; a capped `totalSize`; anonymous deletes nothing.

**Verification:** connector tests and the mocked wire.

### background-refresh/9 — Outline partial sync

**Goal:** list all documents, fetch changed bodies and attachments, delete gone.

**Requirements:** R9, R10

**Dependencies:** background-refresh/6

**Files:**

```
src/indexed/connectors/outline/
```

**Test scenarios:**

- Deleted, archived, moved to an unselected collection; unchanged documents are not fetched;
  missing `total`; a document edited during the listing is kept.

**Verification:** connector tests and the mocked wire.

### background-refresh/10 — GitHub partial sync

**Goal:** issues, pull requests and project boards update partially.

**Requirements:** R9, R10

**Dependencies:** background-refresh/6

**Files:**

```
src/indexed/connectors/github/
```

**Test scenarios:**

- A changed PR or board item is the only one fetched; deleted, transferred, removed from the
  board and filtered-out items are deleted; an edited board field is published; a closed issue
  still on a board stays; differing id casing does not delete and re-add; redacted is kept.

**Verification:** connector tests and the mocked wire.

### background-refresh/11 — Notion alignment

**Goal:** Notion reports as incremental and follows the same safety rules.

**Requirements:** R9

**Dependencies:** background-refresh/6

**Files:**

```
src/indexed/connectors/{_incremental.py,notion/}
```

**Test scenarios:**

- `incremental_blocker` accepts `notion`; incomplete search results raise under strict reads;
  a transient attachment or comment failure never
  replaces a good page under strict reads; the deletion guard applies to its deletions.

**Verification:** `uv run pytest -q tests/unit/indexed/connectors`

### background-refresh/12 — Reuse unchanged chunks

**Goal:** only changed chunks are embedded.

**Requirements:** R10

**Dependencies:** background-refresh/6

**Files:**

```
src/indexed/core/v2/ingestion.py
```

**Test scenarios:**

- One edited chunk of five embeds once, keyed on `embedding_text`; search results equal a rebuild's; reordered chunks
  reuse their vectors.

**Verification:** `uv run pytest -q tests/unit/indexed/core/v2`

### background-refresh/13 — Python 3.14 floor

**Goal:** the package, CI and docs require Python 3.14.

**Requirements:** R10

**Dependencies:** —

**Files:**

```
pyproject.toml, uv.lock, .python-version, .github/workflows/, CLAUDE.md, README.md, installers/
```

**Test scenarios:**

- `requires-python = ">=3.14,<3.15"`; no workflow or installer selects an older version.

**Verification:** full suite on 3.14.

## Progress

| Unit | Status |
|---|---|
| background-refresh/1 | DONE |
| background-refresh/2 | DONE |
| background-refresh/3 | DONE |
| background-refresh/4 | DONE |
| background-refresh/5 | DONE |
| background-refresh/6 | DONE |
| background-refresh/7 | DONE |
| background-refresh/8 | DONE |
| background-refresh/9 | DONE |
| background-refresh/10 | DONE |
| background-refresh/11 | DONE |
| background-refresh/12 | DONE |
| background-refresh/13 | DONE |

## Open Questions

Decided on 2026-12-24: opt-in in user config, interval per source in `indexed.toml` (D1);
1 h default, 5 min minimum (D2); `use` entries refresh too (D3); refresh whatever a connector
supports (D4); partial sync with deletions for all connectors (D5); older Confluence
collections wait for a rebuild (D6); off on Windows at first (D7); confirm each deletion and
guard against mass deletion (D8); documents that leave a query are deleted (D9).
