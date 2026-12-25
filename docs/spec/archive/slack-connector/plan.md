---
type: feature-plan
feature: slack-connector
sibling: tech.md
parent: ../../plan.md
updated: 2026-12-24
---

# Feature: Slack Connector — Plan

**Parent:** [../../plan.md](../../plan.md) · [product](product.md) · [tech](tech.md)

**Status:** implemented. Approved by Lennard 2026-12-24, after a subagent plan review.
**Mode:** subagent-driven. Waves: units 1, 2, 3 in parallel; then 4; then 5 and 6. A
review of the whole branch closes it.

## Global constraints

- Connectors MUST NOT import core. No new dependency (`httpx` is already one).
- Tests mock the Web API with `httpx.MockTransport`; no live call, no real token.
- Tests first. `ty` and ruff clean, coverage above 85%, full suite before the push.
- Keep edits to shared files to what a unit names. Notion (#497) is the model for a new
  connector: `connectors/notion/`.

## Review focus

1. A read fails halfway (429 budget spent, auth error, bad page): nothing is deleted.
2. A thread parent is deleted but its replies stay.
3. A listed channel is left, renamed or archived between updates.
4. A message with no `text` (bot attachments or blocks, file only).
5. Every message in a channel is deleted: the update empties it without crashing.

## Shared contract: raw document (reader to converter)

```python
{"id": str,             # "slack:<channelId>:<rootTs>" or "slack:<channelId>:day:<YYYY-MM-DD>"
 "channelId": str, "channel": str,   # name without "#"
 "threadTs": str | None, "day": str | None,   # exactly one set; day is UTC, from ts
 "url": str,            # root permalink (built even if the root is gone), or first message's
 "messages": [{**slack_message, "permalink": str}],   # oldest first, never empty
 "users": {user_id: display_name}}   # authors and mentioned ids
```

## Units

### slack-connector/1 — Snapshot deletions in core

**Files:** `protocols/connectors.py`, `core/v2/ingestion.py`,
`tests/unit/indexed/core/v2/test_ingestion_update.py`, `_engine_helpers.py`.

**Interface:** `ConnectorRun.snapshot: bool = False` (last field). In `_update_one`, after
`_read_documents` returned: add to `deletions` every id in
`docstore.get_all_ref_doc_info() or {}` not in the read ids. This happens before
`content_changed` is derived. The empty-run shortcut applies only when `not run.snapshot`.

**Tests:** `test_snapshot_deletes_documents_not_yielded`,
`test_snapshot_with_no_documents_empties_the_collection`,
`test_snapshot_read_failure_removes_nothing` (reader raises after one document;
`docstore.json` and `manifest.json` byte-identical), `test_without_snapshot_missing_documents_stay`.

### slack-connector/2 — Config and reader

**Files:** `connectors/slack/{__init__,schema,slack_reader}.py`,
`tests/unit/indexed/connectors/slack/{__init__,fake_slack,test_schema,test_reader}.py`.

**Interfaces:**
- `SlackConfig(channels: list[str] (min_length=1), max_chunk_tokens: int = 512,
  url: str = "https://slack.com/api")`; `url` accepts only the slack.com or slack-gov.com
  API; no token field; `get_token() -> str` reads `SLACK_TOKEN`.
- `SlackReader(token, channels, api_url, *, max_chunk_tokens=512, transport=None,
  sleep=time.sleep, max_attempts=10)`, a `DocumentReader` yielding raw documents. It crawls
  once, on first use.
- `get_reader_details()`: `type="slack"`, `baseUrl` (workspace URL from `auth.test`),
  `apiUrl`, `channelIds`, `channels` (names), `maxChunkTokens`.
- `SlackReadError(RuntimeError)`: the Slack error code and a hint; never the token.
- `fake_slack.FakeSlack`: an in-memory workspace with editable channels and messages,
  exposing `.transport`. Unit 4 reuses it.

**Rules:**
- Resolve every channel before reading; de-duplicate by ID. Refuse `D…` ids before any
  call and `is_im`/`is_mpim` channels. List with `public_channel,private_channel`; on
  `missing_scope` retry with `public_channel`. Follow cursors past empty pages.
- Find threads before filtering: a message with `reply_count`, or with `thread_ts != ts`
  (`thread_broadcast`). A deleted root (`tombstone`) still has its replies read, and stays
  in `messages`.
- `thread_not_found`: raise for a root with `reply_count`; for a root known only from a
  broadcast, keep the broadcast as the thread.
- Skip join, leave, topic, purpose, name, archive and pin notices. A day with nothing left
  yields no document.

**Tests:** names and IDs resolve; same channel twice reads once; DM refused; unknown and
`not_in_channel` raise; cursor paging of history and replies; `has_more` without a cursor
raises; 429 sleeps `Retry-After` then succeeds; spent budget raises; `ok: false`
`ratelimited`, 5xx and network errors retried, 401 not; broadcast not duplicated;
`test_deleted_parent_keeps_replies`; day grouping; missing `users:read` falls back to IDs;
documented permalink form; the token never appears in an error.

### slack-connector/3 — Converter and fields

**Files:** `connectors/slack/slack_document_converter.py`, `test_converter.py`.

**Interface:** `SlackDocumentConverter(max_chunk_tokens: int = 512).convert(raw)` yields
exactly one `{"id", "url", "modifiedTime", "text", "chunks"}` per raw document. Chunk
metadata: `sourceId`, `sourceUrl`, `sourceUpdatedAt`, `channel`, `channelId`, `threadTs`
(threads), `authors`, `messages` (`[{ts, permalink}]`), `links`, `ticketKeys`.

**Rules:** every message renders a line with author, UTC time and content: `text` followed
by its attachments except link unfurls (`from_url`, `is_msg_unfurl`), else block and
attachment text, else file names, else a marker; a tombstone renders
`(deleted message)`. So every metadata change shows in chunk text, which is all the
update hash covers. Chunks pack consecutive messages up to the budget.

**Tests:** `<url|label>` renders `label (url)` and records the URL only; `<@U1>`,
`<#C1|x>`, `<!here>` and `&amp;` render; ticket keys skip code spans and link labels; a
long message splits with no character lost; every chunk is within budget; a reply-only
answer is in the thread document; bot attachment, block-only and file-only messages;
`edited.ts` drives `modifiedTime`.

### slack-connector/4 — Connector, registry, credentials and CLI

**Files:** `connectors/slack/connector.py`, `test_connector.py`; `connectors/registry.py`
(three maps, path key `url`), `connectors/__init__.py`, `protocols/models.py`,
`cli/composition.py`, `cli/utils/{credentials,format}.py`,
`cli/knowledge/commands/{create,_create_commands,_create_options,_create_schema}.py`,
`tests/unit/indexed/test_app.py` (command list), `test_create.py`, `test_credentials.py`,
`tests/system/test_connectors_e2e_cli.py`, registry tests.

**Interfaces:** `SlackConnector` with `META`, `config_spec`, `from_config` (no network),
`reader`, `converter`, `connector_type`. `from_manifest` builds `SlackConfig` directly from
the manifest (`channelIds`, `apiUrl`, `maxChunkTokens`), no config overlay; it raises
`ConfigurationError` without `channelIds`; returns
`ConnectorRun(reader, converter, [], None, snapshot=True)`.

**CLI:** `index create slack --channel/-ch <name|id> -c <collection>`. Notion shape in
`SOURCE_SPECS` (`has_url=False`, `source_path_key=""`); channels has a comma-list
`FieldSpec`. `ensure_slack_credentials` prompts like Notion's and saves to `.env` only.
No `--token`.

**Tests:** create, search (a reply-only answer returns the thread and its permalink), edit
and delete on the fake, update: new text found, deleted thread gone; a failing update
leaves the collection unchanged; empty or missing `channelIds` raises; a GovSlack `apiUrl`
and chunk size replay; the prompted token is in `.env` and not in any TOML.

### slack-connector/5 — Connector eval coverage

`test_connector_suite.py` requires a case per registered connector.
**Files:** `src/indexed/eval/{connector_wire,connector_suite}.py`,
`eval/connectors/{cases.json,report.json,corpus/slack.md}`, `eval/README.md`,
`scripts/measure_connectors.py` (docstring), eval tests.
**Check:** `uv run pytest tests/unit/indexed/eval tests/eval/test_connector_ranking.py`;
`report.json` regenerated with `scripts/measure_connectors.py --write-baseline`.

### slack-connector/6 — Docs

**Files:** `README.md` (internal app, scopes, `SLACK_TOKEN`, command),
`docs/spec/areas/indexing.md`, `docs/spec/{product,plan}.md`,
`docs/spec/tech/connectors/{connectors-implemented,connectors-change-tracking}.md`,
`docs/spec/tech/http-retry-policy.md`.
**Check:** `vibe-spec validate`; `uv run pytest`; `uv run ruff check`; `uv run ty check`;
`uv run python scripts/check_imports.py`; `uv run python scripts/check_sizes.py`.

### slack-connector/7 — Age and thread limits

**Files:** `connectors/slack/{schema,slack_reader,connector}.py`, the Slack CLI option and
command, `fake_slack.py`, Slack tests, `README.md`. Names and rules: [tech.md](tech.md)
"Limits".

**Tests:** defaults are 365 and 500; `0` turns each off; `oldest` is the UTC day start; the
501st-newest thread is dropped and logged, loose messages stay; a broadcast of a dropped
thread does not bring it back; `update` replays both values; a thread that ages out leaves
the index.

## Requirements trace

| Requirement | Units |
|---|---|
| R1, R8 | 2, 4 |
| R2, R3 | 2, 3, 4 |
| R4, R5 | 1, 4 |
| R6 | 1, 2 |
| R7 | 2, 4 |
| R9 | 3 |
| R10 | 7 |
