---
type: feature-tech
feature: slack-connector
sibling: product.md
parent: ../../tech.md
updated: 2026-12-24
---

# Feature: Slack Connector — Tech

**Product:** [product.md](product.md) · **Plan:** [plan.md](plan.md)

## Slack facts (docs.slack.dev, read 2026-12-24)

- Internal apps: `conversations.history` and `.replies` are Tier 3 (50+ per minute), up
  to 999 or 1000 messages a page. Unlisted distributed apps: 1 per minute, 15 messages.
- 429 carries `Retry-After` in seconds.
- `history` returns parents and unthreaded messages; replies need `replies`.
- Permalink: `https://<ws>.slack.com/archives/<channel>/p<ts without dot>`; a reply adds
  `?thread_ts=<root>&cid=<channel>`.

## Approaches to updating

| Way | Trade-off |
|---|---|
| **Re-read listed channels in full; embed only changed documents** (chosen) | Sees every edit and deletion. One `replies` call per thread. |
| Re-read a recent window | Fast. Misses older edits and deletions (fails R4). |
| Events API or Socket Mode | Needs a running listener. |

An edited reply does not change its parent, so a "changed threads only" shortcut would
miss edits.

## Design

Core deletes under `snapshot` only after every listed channel was read in full. A rate
limit, auth error or partial page raises first, so it can never remove documents. A
unit test pins this. Automatic refresh (background-refresh branch) treats `slack` as not
incremental and skips it.

`connectors/slack/`: `schema.py` (`SlackConfig`: `channels`, `max_chunk_tokens`, `url`, the two
[limits](#limits-r10); no token field), `slack_reader.py` (sync `httpx`, one request at a time), `slack_document_converter.py`,
`connector.py`. Registered as `slack` / `sources.slack`.

- **Scopes:** `channels:history`, `channels:read`, `users:read`; private channels add
  `groups:history`, `groups:read`.
- **Channels:** names via `conversations.list`, IDs via `conversations.info`. The manifest
  stores `channelIds`, so a rename keeps the channel.
- **Documents:** `slack:<channel>:<root ts>` (parent permalink) and
  `slack:<channel>:day:<date>` (first message permalink).
- **Chunks:** consecutive messages packed to `max_chunk_tokens` (4 characters per token),
  longer messages split. Each starts with the channel, and in a thread a root quote.
- **Fields:** chunk metadata has `sourceUrl`, `channel`, `channelId`, `threadTs`
  (threads), `authors`, `messages` (`[{ts, permalink}]`), `links`, `ticketKeys`.
  `links` are recorded URLs, not label text. `ticketKeys` match `ABC-123` outside code.
- **Deletions:** `ConnectorRun.snapshot=True`; core deletes every stored document the run
  did not yield. No state file.
- **Errors:** transient failures (429, 5xx, network, `ratelimited`, `internal_error` and
  similar) retry up to 10 times with backoff; `Retry-After` is honoured up to 3600 s, a
  longer one raises at once. Any other `ok: false` raises at once with the Slack error code
  and a hint. Details: [HTTP retry policy](../../tech/http-retry-policy.md#slack-exception).
- **Reader rules as built:**
  - A message with `thread_ts` is read as a thread, even when its root is not in history.
  - A thread whose history shows `reply_count`, but whose `replies` answer holds only the
    root, raises.
  - A root visible in history stays in its document when `replies` says `thread_not_found`
    and history showed no `reply_count`.
  - A `conversations.history` page without a boolean `has_more` raises.

## Why absence proves deletion

The lesson "an update that deletes by absence must prove absence per item" applies.
`history` and `replies`, paged to the end, enumerate a channel; they are not a search
index. So a document missing from a complete read is gone or expired. Anything less than a
complete read raises. A deleted thread parent stays listed, so its replies stay.

## Limits (R10)

`SlackConfig.max_age_days = 365`, `max_threads = 500` (both `>= 0`, `0` = none), flags
`--max-age-days` and `--max-threads`, manifest keys `maxAgeDays` and `maxThreads`. The age
cutoff is the start of the UTC day N days ago, passed to `history` as `oldest`, so day
documents stay stable within a day. The thread limit keeps the newest roots per channel.
Loose messages are bounded by age only. A root outside either limit is dropped with its
replies and broadcasts.

## Verification

Tests mock the Web API with `httpx.MockTransport`. No live token exists: real payload
shapes, scope sufficiency, constructed permalinks, real throttling and the free-plan
cutoff are unverified.

**Known limit:** a workspace domain change does not re-embed permalinks. `sourceUrl` is
chunk metadata, and the update hash covers only chunk text.
