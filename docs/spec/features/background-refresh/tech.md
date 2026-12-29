---
type: feature-tech
feature: background-refresh
sibling: product.md
parent: ../../tech.md
updated: 2026-12-27
---

# Feature: Background Refresh — Tech

**Parent:** [../../tech.md](../../tech.md)
**Requirements:** [product.md](product.md)
**Plan:** [plan.md](plan.md)

**Status:** IN PROGRESS. Python 3.14 only (unit 13). Strict reads, attachment handling, the no-change skip, the capability
check, the publication lock, partial sync (contract, Jira, Confluence, Outline, GitHub,
Notion), chunk reuse, the scheduler, the worker and the `refresh` key are built. Nothing is
checked against a live tenant ([plan.md](plan.md)).

## Approaches

| Approach | For | Against |
|---|---|---|
| Thread in the server, like `mcp/watch.py` | reuses the loaded model | connector settings travel through the shared config overlay, so concurrent builds can mix one source's URL or query into another; embedding and parsing compete with search; a hung request cannot be stopped; worker imports have raced search before (#335, #358) |
| **Child process per refresh** (chosen) | own config overlay and imports, can be timed out and killed, memory returns afterwards | loads the model again, a few seconds per run |
| OS scheduler running `index update` | no server code | setup per machine, nothing for the server to report; a daemon by another name |

## What exists

- `engine.update` already holds `collection_guard`, a cross-process file lock
  (`core/collection_guard.py`; on Windows it gives up after about ten seconds), so CLI and server writes are serialised.
- Publication is build-aside plus rename (`core/v2/persist.py`); `core/recovery.py` cleans
  up after a killed writer.
- Every successful update, empty ones included, sets the manifest's `updatedTime`.
- `from_manifest` replays the stored query or selection of each remote connector; partial
  sync decides what to read, not a date.
- `config/source_declarations.py` already parses `[sources]`.
- Since [#493](https://github.com/LennardZuendorf/indexed/pull/493) an eligible search runs
  in a shared worker process (`core/runtime*.py`), else in the caller. Scope, source status
  and freshness stay in the caller.

## Parts

| Part | Where | Does |
|---|---|---|
| Strict reads | `utils/strict_reads.py` | a context flag readers check before swallowing an error |
| State and policy | `core/refresh_state.py` | due time, backoff, the sidecar file; pure, injectable clock |
| Capability | `connectors/` (per type) | `incremental_blocker(reader_details)` |
| Worker | `mcp/refresh_worker.py`, run with `python -m` | refresh one collection, record the result |
| Scheduler | `mcp/refresh.py` | lifespan task: tracks scopes, spawns workers |
| Gate | `MCPConfig`, `resolve_refresh_interval` in `core/facade_config.py` | `refresh_enabled`, `refresh_interval` |

The scheduler imports no engine or connector module, and nothing is imported with the gate off.

## Scheduler

- The server does not know its repositories at startup: scope is per request
  ([mcp-request-scope](../mcp-request-scope/tech.md)). Each resolved definition registers its
  collections under `(collections_path, name)`, with the interval from that definition; the
  whole-store fallback registers nothing.
  A later read of the same definition replaces its entry. A startup definition
  (`--workspace`, `INDEXED_WORKSPACE`, CWD), if any, registers at start. Registering
  never blocks the request.
- `refresh_enabled` and `refresh_interval` come from the global `config.toml` and the
  process environment as it was before any `.env` was loaded. The usual chain reads a
  repository's `./.indexed/config.toml`, and loads its `.env` files into the environment.
- One asyncio task wakes every 30 s and starts **at most one worker at a time**, the least
  recently started first. A collection that a worker leaves due (busy, or died before
  recording why) is tried again after five minutes. One that cannot be refreshed (exit 4)
  waits until its manifest changes.
- Due: `now ≥ updatedTime + interval`, and `now ≥ nextAttemptAt` after a failure. A manual
  `index update` moves `updatedTime`, so it counts.
- The worker gets `stdin=DEVNULL` and output captured in a temporary file: on stdio
  transport the parent's streams are the MCP protocol, and nothing may prompt. It runs as
  `python -I` from `/` in a new session, so neither `PYTHON*` variables nor the server's
  directory can inject modules, and a terminal signal does not hit it. It is a `subprocess.Popen`, not an asyncio subprocess,
  whose transport would kill it, perhaps mid-publication, when the loop closes.
- A worker stops itself after 30 minutes, so it cannot outlive a killed server holding the
  lock. A server whose lifespan ends (the client closes the connection, Ctrl-C) also sends
  it a terminate signal; one ended by SIGTERM or SIGKILL may not, and then the worker
  finishes by itself or at its limit. The worker defers both while it publishes, because a kill between the two renames leaves no canonical directory.
- A shutdown does not count as a failure: the worker restores the previous state. A refresh longer than the server's life never
  completes; manual update remains.
- Page requests without a timeout (both Confluence readers) get one.
- On Windows refresh stays off at first (D7).

## One writer

The worker takes `collection_guard(path, blocking=False)`, a new option. Busy: exit, try
at a later tick. Held: read `updatedTime` and the state again, and exit if no longer due.
The slow imports and the capability check come before the guard. Only then call `engine.update`, which re-enters the lock it already holds. So N servers
produce one refresh per interval. A manual command still waits for a running refresh.

## State

`<collections>/.indexed-refresh/<name>.json`, outside the collection directory so the
swap does not drop it; written atomically under the collection lock.

```json
{"createdTime": "…", "lastAttemptAt": "…", "consecutiveFailures": 2,
 "nextAttemptAt": "…", "error": "401 from the GitHub API; check GITHUB_TOKEN"}
```

- The worker records the attempt as a failure **before** fetching and removes it on success,
  so a crash or timeout still backs off and cannot starve other collections.
- While it runs, the worker holds an exclusive `flock` on `<name>.lock` beside the sidecar. A
  status read that finds the unfinished record and the lock held shows no failure, not even an
  earlier one, which the record has replaced. A dead worker's lock is freed by the OS, so its
  record shows as a failure; no pid is stored, so pid reuse cannot hide it. On Windows, where
  refresh is off, there is no lock. The empty lock file stays: unlinking it would race.
- Success time is not stored: `updatedTime` is the only source of it. A success newer than
  `lastAttemptAt` clears the failure.
- Delay after failure *n*: `min(interval × 2ⁿ, 24h)`.
- A different `createdTime` means the collection was rebuilt: ignore the file.
  `index remove` deletes it; discovery skips the directory.
- `error` is one truncated line with credentials and URL user info removed.

## Credentials

The worker holds the person's tokens and runs unattended, so a repository's `.env` must
neither run code in it nor change where a token is sent. The loader already limits such a
file to credentials and `INDEXED__*` outside `sources` and `developer`
([.env hierarchy](../../tech/config/config-env-loading-hierarchy.md)). The worker is
narrower: it gets the environment from before any `.env`, plus the connector credential
variables loaded since (the names in `CREDENTIAL_ENV_VARS` and their `INDEXED__SOURCES__…`
forms, which only the global `.env` can set). `gh` inherits the same environment. It
starts in `/`, so it loads only the global `.env` itself and reads the global config. A
missing variable is an ordinary failure that names it. A connector proves its identity
before listing, so a revoked token cannot read as an empty success. URL, query and repositories come from
the **manifest**, never from `indexed.toml`, so a committed file cannot redirect a token. It
can only change the pace.

## Fixes the unattended path needs

1. **Partial reads must fail.** `utils/batch.py` skips items that error and stops quietly
   on an empty page, Outline drops a document whose body fetch failed, and Confluence Cloud
   turns a failed comment fetch into an empty list. Publishing that loses content and can
   advance the cutoff past it. The worker asks for strict reads: any skipped item, document
   or failed comment fetch raises. A failed Confluence comment or attachment listing raises
   with or without strict reads. Attachments follow fix 4. Manual update keeps today's
   behaviour.
2. **No change, no rewrite.** `_update_one` rebuilds and swaps the index whenever the
   reader returned documents, and a returned document can be identical to the indexed one. When every hash matches and nothing was deleted, write only the manifest.
   This avoids rewriting the storage files. The loaded-collection cache also stamps the
   manifest, so the next search still reloads; that is accepted.
3. **Reading during a swap.** Between the two renames the canonical directory is missing:
   selection resolution reports the source `missing`, `status` raises or drops it, search and
   `expand` fail. A per-collection **publication lock** (`utils/publish_lock.py`) closes this:
   `replace_dir` holds it exclusively around its renames, and every read of a collection's
   files holds it shared. A dead writer's lock is released by the OS. It is separate from
   `collection_guard`, so readers never wait for a fetch or an embedding. Rules:
   - Order: `collection_guard`, then publication lock. Never request the guard while reading.
   - Recovery on a read path tries the guard without blocking and, if busy with the canonical
     directory present, skips silently. It decides "missing, writer live" under the lock and
     sweeps outside it. Today a reader can block on the guard when a dead writer left a
     staging directory, which with this lock would deadlock.
     If the canonical directory is missing and the guard is busy, a dead writer's `.trash-`
     strand means that another process is restoring it: retry for up to five seconds, holding
     no lock.
   - A thread holds the lock of one collection at a time. Two readers that nest two
     collections in opposite order would deadlock behind two waiting publishers. The lock and
     the guard raise when these orders are broken.
   - The new directory has its change-tracker state (`state.json`) before the swap: a rebuild
     writes it first, an update carries the old one until `post_run` replaces it. Otherwise a
     reader finds no baseline between the swap and `post_run`.
   - Selection resolution also accepts a killed writer's `.trash-` strand, because it runs
     before the recovery that restores it.
   - `index remove` deletes under the exclusive lock.
   - Only a publisher, or a reader that owns the store, creates lock files. They are 0600, so
     files made by `sudo indexed index search` would shut the owner out. A reader that cannot
     open them reads without the lock.
   - Listings take names from canonical directories and `.trash-` strands, then check each
     under the lock, so a collection mid-swap is not omitted.
   - The caller of the shared worker releases before sending its request; the worker locks
     to load the index. Its generation check takes no lock: a swap makes it fail, and the
     caller then searches for itself.
   - Checkout leases ([#494](https://github.com/LennardZuendorf/indexed/pull/494)): take the
     lease first, the publication lock inside it. Several leases may be held at once, still
     one publication lock. A generation is not swapped after it is bound, so the lease is
     what protects it; the shared read code locks it too, which costs nothing. The lock files
     lie beside the generation and are retired with it.
   - A new checkout collection is moved into place under the guard and the publication lock,
     and only if its name is still free.
   - Windows has no shared mode here: readers take nothing, as today.
4. **Attachments.** A failed download converts a document with fewer chunks, which replaces
   the good version. Under strict reads, listing failures and transient download errors
   (network, timeout, 401, 408, 429, 5xx) raise. 403, 404, oversize and parse errors stay
   warnings, so one unreadable file cannot block a source forever.
5. **Attachment setting.** Jira and Confluence did not store `includeAttachments`, so an update
   took it from the current config. Store it in the reader details and replay it. Older Jira
   manifests show it in `fields`; an older Confluence manifest cannot, see D6.

## Partial sync

Jira, Confluence, Outline, GitHub and Notion use partial sync; files already list, compare and
delete.

| Approach | For | Against |
|---|---|---|
| **List, compare, fetch** (chosen) | finds edits and deletions the same way everywhere; no state file | one cheap listing of the whole source per update |
| Provider change feeds, audit logs, webhooks | smaller requests | deletions mostly need admin rights or a public endpoint |
| Periodic full rebuild | no new code | refetches and re-embeds everything |

### Contract

Signatures and obligations are in `protocols/sync.py` (`SourceSync`, `Listing`, `Fetched`);
the plan, guard and state file are in `core/v2/sync.py`, because `core` cannot import
`connectors`. A connector hands the engine `ConnectorRun.sync` for updates and a `sync`
attribute for `create`; without them it behaves as before.

- A connector first proves who it is (`/myself` or the equivalent). An anonymous answer is a
  failure: Jira Cloud search can answer a bad token with 200 and public results only.
- It lists what exists: `listing(known_ids) -> Listing(items: {doc_id: token},
  containers: {doc_id: container}, unsure, missing)`. The token is opaque and changes whenever
  the document would render differently. `missing` names configured repositories or Outline
  collections that are gone, as the same strings as `containers`. Listings are always strict,
  follow the cursor or next link until there is none, and never stop on a reported total.
- An existing id never changes its format: where the source matches case-insensitively, the
  connector does too, and reports the indexed id.
- `fetch(ids)` yields `Fetched(doc_id, raw, complete, token=None)`. An item gone between listing
  and fetch is not yielded and is no failure; a yielded one must convert to a document.
  `complete` is false when anything was skipped; under strict reads the engine then fails.
- A per-collection `sync_state.json`, published with the index, holds
  `{version, tokens, containers, absent_since}`. A token is written only for a document read
  completely. Missing or different means fetch. `create` writes it; the no-change path writes
  it too. It stores the **listing's** token, so an edit between listing and fetch is fetched
  next time. `Fetched.token` replaces it only where the token depends on something a fetch
  alone shows; the parts a listing can see still come from the listing. What the source can never give (a permanently unreadable attachment: 403, 404,
  oversize, parse error; a block it cannot render) still counts as complete.
- A collection without it fetches everything on its first manual `index update`, without
  re-embedding unchanged chunks. The worker skips it and says so: a full fetch may not fit
  its 30 minutes.
- `plan_sync(listing, tokens, known_ids)` returns what to fetch and the deletion candidates.
- `confirm_gone(ids, absent_since=…) -> set[str]` asks the source about each candidate. Only
  confirmed ids are deleted. This covers offset paging that skips items while the source
  changes, search index lag and truncated listings. `absent_since` maps each candidate to when it was
  first found absent. A source that needs two absences deletes only when the two sightings are
  at least one hour apart (`MIN_ABSENCE` in `protocols/sync.py`).
- A refetched document whose text is equal but whose metadata differs is still updated, with
  its vectors reused.

### Per connector

| Source | Token | Confirm a candidate | Note |
|---|---|---|---|
| Jira | `updated` + hash of comment total, listed comment ids and `updated`, attachment ids | by key (missing or renamed is gone), then the stored query with numeric ids (Cloud: `reconcileIssues`, 50 at a time; a warning keeps the chunk). Server: its index can lag, so a control query `id in` runs without the stored clause, an id it lacks is kept, and one the stored query misses is gone only after `MIN_ABSENCE` | fetch with `issue/bulkfetch`, unresolved keys again singly; Server splits a batch on 400, 500, 502, 504 and read timeouts, and keeps a candidate on 403 or a non-Jira 404. A truncation warning fails the listing; redirects are refused |
| Confluence | hash of page version, ancestor ids and titles, comment and attachment ids and versions | GET by id: trashed or deleted is gone at once; 404, 403 or current but not in the CQL: gone only if absent twice, at least an hour apart | titles of ancestors are indexed; comments and attachments do not bump the page version |
| Outline | `updatedAt` | `documents.info`: archived, deleted, unpublished or out of the selected collections | page until a short or empty page; `total` may be absent |
| GitHub | item `updatedAt`, plus the board item's for boards | by node or number, with filters and board membership | repository names match case-insensitively, indexed ids keep their form; delete only what neither a repo nor the board returns; redacted content is `unsure` |
| Notion | its own `notion_state.json` | by id with its way up; a filtered row by its query again | a cut-off database query raises (narrow with `database_filters`, recreate); a cut-off search only warns, since every indexed page is asked for by id |

Outline lists by creation date, so an edit during the listing moves no row. A configured
collection that `collections.list` no longer returns is `missing`. `documents.info` answering
404 `not_found` is gone. A 403 never deletes: it is the same answer for lost access and for a
trashed document seen by a read-only token, so the document is kept with a warning. So is a
draft unpublished by someone else. The identity check needs the `auth.info` scope, and a
collection selection is always replayed from the manifest, `None` included.

Confluence lists a page's comments with `depth=all` wherever the nested list is partial or, on
Server, first-level only; its identity check reads the user `type`, since anonymous answers
200. Listings are sequential and honour `Retry-After`. Comment and attachment reads follow
every next link.

Atlassian deprecated the v1 content, child comment and child attachment reads under RFC-19, and
Cloud sites answer them with 410; v1 `content/search`, `user/current` and the attachment download
(`content/{id}/child/attachment/{attId}/download`) are not deprecated. Cloud lists and fetches
pages and comments (`type=comment and container=…`) with CQL, because v2 `inline-comments` answers
404 for many commented pages; it lists attachments with v2 and downloads them with v1, since a v2
`downloadLink` answers 401 to an API token. `childTypes` spares pages without children any request.
A child list that is empty or 404 is checked against the page itself and never taken as empty or as
a missing page. A current page absent twice is deleted only if CQL by id, before and after, returns
it and the same search within the query does not; search warnings keep it.

Unverified against live tenants:

- Jira: whether editing or deleting a comment or attachment moves `updated` (only listed ids and
  the comment total join the token); a bad or revoked token on Cloud and Server; Server's status
  for an issue without permission and for `id in` with an unindexed id; comment totals under
  restricted visibility; `id in` with `reconcileIssues` on Cloud.
- Confluence: everything, notably v1 `content/search` expansions after the v1 removal, whether
  `childTypes.comment` and `container=<id>` cover inline comments, and v2 attachment ids in the
  v1 download path.
- Outline: whether rename, move and attachment changes move `updatedAt`; older releases.
- GitHub: `NOT_FOUND` error shapes, transferred and redacted items, board cost, GHES. The four
  legacy board queries of `read_all_documents` are invalid against the public schema; `create`
  and `update` do not use them.
- Notion: no live workspace; the list of Notion-hosted file hosts.

### Deletion safety

Checked **before** confirmation, on the state file's containers (else `container_of`). A
candidate is **pending** when an earlier run asked about it and kept it (the ids in the state's
`absent_since`); the others are new. The update is refused, and the index kept, when:

| Rule | Refuses when |
|---|---|
| Empty listing | the listing is empty and the index is not, pending or not |
| Missing source | a new candidate lies in a configured repository or Outline collection that disappeared (`missing`), or in no known container while one is missing |
| Container | a project or space holding at least 20 documents disappears and at least one of them is new |
| Half | the index holds at least 20 documents and the new candidates are more than half of those not pending: `new * 2 > known - pending` |

Pending documents alone never refuse, so documents a source cannot prove gone do not block every
later update. They still count towards a container's size and are left out of the half rule's
comparison, so a mass deletion cannot slip through over several runs. `index update <name>
--allow-deletions` overrides (one named collection only) and the error names that command; the
worker never does. Remote connectors only, Notion included.

### Chunk reuse

A changed document is re-chunked; a chunk whose embedded text matches an old chunk of the
same document reuses its vector (`_update_one`), keyed on `embedding_text`. Vectors are read
before the old nodes are deleted.

Releases 0.0.x embedded the path line too. In a collection one of them created (the
manifest's `indexedVersion`), a chunk with a path line is embedded again, never reused.

### Capability

`incremental_blocker` blocks a Confluence reader without `includeAttachments`, `localFiles`
(watched instead) and unknown types. The server's `refresh_blocker` (`cli/composition.py`) also
skips checkout-managed collections and one without `sync_state.json`, naming
`index update <name>`.

## Reporting

- `refreshed_at` is the manifest `updatedTime` of the index that answered: on each search
  `sources` record (a source that failed takes it from the status the caller already reads)
  and on the `expand` document. A checkout-managed source that failed has none, because the
  collection's own manifest keeps the time of the first build. Added fields, so the
  schema names stay; CLI `--simple-output` shares them.
  The fields are in [the contract](../../tech/app/app-search-result-contract.md).
- `inspect` and the status resources: a `refresh` block from the sidecar
  (`last_attempt_at`, `consecutive_failures`, `next_attempt_at`, `error`). `inspect` shows
  it only while the last refresh failed. The resources always carry it, with `state`: `off`,
  `not_incremental` (with a `reason`) or `on` (with `interval_seconds`).

## The `refresh` key

A field of its own on `SourceDeclaration`, not a build option: project-init's *changed*
state must ignore it. It is `"off"` or an interval like `"30m"`, held as seconds; under five
minutes is refused. On a `files` source it is an error that points to `watch_enabled`.
`WorkspaceSelection.refresh` carries the values to the scheduler, so a `use` entry and a
declared source without the key take `[mcp] refresh_interval`. The scheduler exists only
when the user turned refreshing on, so the committed file can change the pace or turn
refresh off, never enable it.
`version = 2` refuses unknown keys, so the key should ship in the same release as
`version = 2` itself; otherwise a file using it breaks the older release.

## Managed checkout collections

[#494](https://github.com/LennardZuendorf/indexed/pull/494) is merged. Managed checkout
collections refuse `engine.update`; the scheduler skips them. They hold local files only, for
which `incremental_blocker` already names watching, so the two rules agree.

## Testing

Fake clock for due and backoff. Two real processes for one-writer. Out-of-process stdio
server against the mocked wire of `eval/connectors/`: edit, fail, recover, search during
refresh. A gate-off test that asserts no import and no request.
