---
type: feature-product
feature: slack-connector
sibling: tech.md
parent: ../../product.md
updated: 2026-12-24
---

# Feature: Slack Connector — Product

Slack threads become searchable next to code, docs and tickets, so a decision made in
chat can be found and cited ([#479](https://github.com/LennardZuendorf/indexed/issues/479)).
Its links and ticket keys feed the linked-evidence slice
([#148](https://github.com/LennardZuendorf/indexed/issues/148)).

**Architecture:** [tech.md](tech.md) · **Plan:** [plan.md](plan.md)

## Scope

| Owns | Does not own |
|---|---|
| `connectors/slack/`, snapshot deletions | DMs, files, live events, scheduled refresh |

## Requirements

- **R1** `indexed index create slack --channel …` MUST index only the listed channels,
  by name or ID. There is no "all channels" mode.
- **R2** Each thread MUST be one document with channel, authors, timestamps and a
  permalink. Unthreaded messages MUST be grouped per channel and UTC day.
- **R3** An answer present only in a reply MUST return that thread.
- **R4** `index update` MUST pick up new, edited and deleted messages of any age.
- **R5** The index MUST mirror Slack: a message Slack no longer returns (deleted or
  expired) leaves the index on the next update.
- **R6** Rate limiting MUST slow a run and MUST NOT truncate it. A page that cannot be
  read MUST fail the run and leave the previous collection unchanged.
- **R7** The token MUST come from `SLACK_TOKEN` (environment or `.env`), never TOML.
- **R8** DMs and group DMs MUST be refused. A private channel is read only when listed.
- **R9** Messages MUST carry permalinks, recorded links and ticket keys as fields.

R9 fields are stored per chunk for #148. The `indexed.search/1` payload does not show
them; a hit shows the document permalink.

- **R10** By default the index MUST hold only the last 365 days and, per channel, the
  newest 500 threads. Both limits MUST be configurable, `0` turns one off, and `update`
  MUST replay them. Age counts from a thread's first message. What falls outside leaves the
  index on the next update. A run that drops threads over the limit MUST say so.

## Not in scope

DMs, file and canvas contents, huddle transcripts, live events, `indexed.toml` declared
sources, a `--token` flag.

## Limits to tell the user

- Each user creates an **internal** Slack app in their own workspace. Apps distributed
  outside the Marketplace get 1 request per minute.
- A bot token reads only channels the bot has joined.
- An update re-reads every listed channel, with one request per thread: about 20 minutes
  per 1,000 threads at Slack's published minimum for internal apps.
