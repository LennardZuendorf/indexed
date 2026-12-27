# Sources

| Source | Description |
|--------|-------------|
| **Local Files** | `.pdf`, `.docx`, `.pptx`, `.md`, `.xlsx`, `.html`, images, code and other text formats |
| **Jira** | Cloud and Server/Data Center with JQL filtering |
| **Confluence** | Cloud and Server/Data Center with CQL filtering |
| **Outline Wiki** | Cloud or self-hosted, with attachments and OCR |
| **Notion** | Pages and database rows shared with an integration, with attachments, OCR and page comments |
| **GitHub** | Issues, PR threads, and Projects v2 boards — github.com, GHE, or self-hosted GHES; whole conversation (paginated past 100 comments, explicit truncation past 1000); project single-select and text fields |

A source is created with `indexed index create <source>` ([Command line](cli.md)) or declared
in [`indexed.toml`](indexed-toml.md#declaring-sources-version--2). GitHub reads issues by
default: add `--include-pull-requests` for PR threads or `--project owner/number` for a board.
A declared `github` source reads issues only.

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
