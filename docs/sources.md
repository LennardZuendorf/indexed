# Sources

| Source | Description |
|--------|-------------|
| **Local Files** | `.pdf`, `.docx`, `.pptx`, `.md`, `.xlsx`, `.html`, images, code and other text formats |
| **Jira** | Cloud and Server/Data Center with JQL filtering |
| **Confluence** | Cloud and Server/Data Center with CQL filtering |
| **Outline Wiki** | Cloud or self-hosted, with attachments and OCR |
| **Notion** | Pages and database rows shared with an integration, with attachments, OCR and page comments |
| **GitHub** | Issues, PR threads, and Projects v2 boards — github.com, GHE, or self-hosted GHES; whole conversation (paginated past 100 comments, explicit truncation past 1000); project single-select and text fields |
| **Slack** | Listed channels, by name or ID; threads and daily messages with permalinks. DMs are not indexed |

A source is created with `indexed index create <source>` ([Command line](cli.md)) or declared
in [`indexed.toml`](indexed-toml.md#declaring-sources-version--2). GitHub reads issues by
default: add `--include-pull-requests` for PR threads or `--project owner/number` for a board.
A declared `github` source reads issues only. On a terminal, `indexed init`
can ask for new sources and [write that file](indexed-toml.md).

## Credentials

Credentials come from the environment or `.env`, never from `indexed.toml`:

| Source | Variables |
|---|---|
| GitHub | `GITHUB_TOKEN` |
| Jira / Confluence Cloud | `ATLASSIAN_EMAIL`, `ATLASSIAN_TOKEN` |
| Jira Server / Data Center | `JIRA_TOKEN`, or `JIRA_LOGIN` and `JIRA_PASSWORD` |
| Confluence Server / Data Center | `CONF_TOKEN`, or `CONF_LOGIN` and `CONF_PASSWORD` |
| Outline | `OUTLINE_API_TOKEN` |
| Notion | `NOTION_TOKEN` |
| Slack | `SLACK_TOKEN` |

GitHub falls back to `gh auth token` when `GITHUB_TOKEN` is not set.

## Notion

Create an integration at notion.so/my-integrations, share the pages to index with it, and
set `NOTION_TOKEN` (environment or `.env`, never TOML). Without a selection, everything
shared with the integration is indexed. Narrow it with the options of
`indexed index create notion`, or in `config.toml`:

```toml
[sources.notion]
pages = ["<id or URL>"]       # these pages and everything under them
databases = ["<id or URL>"]   # every row of these, with its subpages
exclude = ["<id or URL>"]     # leave out a page tree or a database; wins over both

[sources.notion.database_filters."<database id>"]   # a Notion filter object
property = "Status"
status = { does_not_equal = "Draft" }
```

`pages` and `databases` add up. A filter narrows a database already in the selection.
`indexed index update` replays the selection the collection was created with, so create it
again to change it.

## Slack

Create an internal app in your own workspace with the bot scopes `channels:history`,
`channels:read`, `users:read` and `files:read`, plus `groups:history` and `groups:read` for private
channels. Apps distributed outside the Marketplace get 1 request per minute. A bot token reads
only the channels it has joined (`/invite`). Set `SLACK_TOKEN` in `.env` or the environment
(there is no `--token` flag, and never TOML), then run `indexed index create slack --channel general -c slack`.

`indexed index update` re-reads every listed channel, so new, edited and deleted messages are
picked up (about 20 minutes per 1,000 threads). Messages Slack no longer returns leave the
index, and so do threads and days that have passed the age limit or dropped out of the
newest-threads limit. DMs are not indexed.

By default the last 365 days and the newest 500 threads per channel are indexed; change this with
`--max-age-days` and `--max-threads` (`0` for no limit), re-creating an existing collection with `--force`.

Besides message text and attachments, this indexes:

- tables and file names, also in messages that have text;
- the contents of files shared in messages (text, HTML and canvases, and PDF, DOCX, PPTX and
  XLSX), added to that message's thread or day. Images, audio, video, other formats and files
  over 10 MB give their name only;
- each channel canvas, as its own result linking to the canvas. The age and thread limits do
  not apply to it.

Canvases and file contents need the `files:read` scope; add it and reinstall the app, or turn
them off with `--no-include-files`. The token is sent only to Slack's API and file hosts. Slack
Lists are not indexed. Not yet verified against a live Slack workspace.

To declare the source in `indexed.toml` (the token still comes from `SLACK_TOKEN`):

```toml
[sources.acme-chat]
type = "slack"
channels = ["general", "C0123456789"]
max_age_days = 365      # optional; 0 for no limit
max_threads = 500       # optional; 0 for no limit
include_files = true    # optional
```
