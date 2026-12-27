---
type: tech
updated: 2026-12-25
applies: "src/indexed/connectors/slack/**"
---

# Slack connector

Listed channels only, one document per thread; other messages group by channel and UTC day.
Channel canvases are their own documents. DMs and Slack Lists are not read. Nothing is
verified against a live workspace; payload shapes come from Slack's documentation.

- **Token:** `SLACK_TOKEN` from the environment or `.env`. No config field or flag.
- **App:** an internal app. Distributed non-Marketplace apps get 1 request per minute.
- **Scopes:** `channels:history`, `channels:read`, `users:read`, `files:read` (unless
  `include_files=false`); private channels add `groups:*`.
- **Update:** every run re-reads the channels; an edited reply does not change its parent.
  `ConnectorRun.snapshot` deletes what the run did not yield.
- **Complete or raise:** a partial page, failed download or parser fault raises, so it never
  removes or replaces stored text. Only bad input files fall back to a name, with a warning.
- **Limits:** `max_age_days` 365 and `max_threads` 500 per channel, `0` = off. Age counts
  from a thread's first message; canvases are exempt. `update` replays both.
- **Downloads:** https to Slack's file hosts only, redirects re-checked, size capped.
- **Declared sources:** `indexed.toml` takes `type = "slack"`. It reads the channels the
  repository lists with your token.
- **Fields for linking:** chunks carry `sourceUrl`, `channel`, `channelId`, `threadTs`,
  `authors`, `messages` (`ts`, `permalink`), `links`, `ticketKeys`. Search payloads omit them.
