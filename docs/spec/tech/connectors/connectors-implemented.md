---
type: tech
updated: 2026-12-27
applies: "src/indexed/connectors/**"
---

# Implemented Connectors

| Connector | Location | Protocol | Auth |
|-----------|----------|----------|------|
| **FileSystemConnector** | `.../connectors/files/` | Local FS | None |
| **JiraCloudConnector** | `.../connectors/jira/` | REST API | Email + Token |
| **JiraConnector** (Server/DC) | `.../connectors/jira/` | REST API | Token, or login + password |
| **ConfluenceCloudConnector** | `.../connectors/confluence/` | REST API | Email + Token |
| **ConfluenceConnector** (Server/DC) | `.../connectors/confluence/` | REST API | Token, or login + password |
| **OutlineConnector** | `.../connectors/outline/` | REST API | Bearer token |
| **NotionConnector** | `.../connectors/notion/` | REST API (`notion-client`) | Integration token |
| **GitHubConnector** | `.../connectors/github/` | GraphQL API | Token (or `gh auth token`) |
| **SlackConnector** | `.../connectors/slack/` | REST API (`httpx`, Web API) | App token (`SLACK_TOKEN`) |

(All paths under `src/indexed/connectors/`. Git history is not a registry connector:
`git_history.py` reads a files checkout when `developer.history` is on.)

## Partial sync

Every remote connector above except Slack updates by partial sync; per-connector tokens and
confirmation rules are in [background-refresh](../../features/background-refresh/tech.md#per-connector).
Slack re-reads its channels in full (`ConnectorRun.snapshot`), is not refreshed unattended and
has no deletion guard. A GitHub pull request read without its link fields gets a token that
never matches, so the next update asks again. An update that changes only recorded links still
rewrites the index.

## Jira partial sync

`jira/sync.py` implements `indexed.protocols.sync` for both flavours; the stored JQL runs
unchanged (no date cutoff). Contract and safety rules:
[background-refresh](../../features/background-refresh/tech.md) § Partial sync.

- Identity (`/myself`, and `X-Seraph-LoginReason` on every response) is checked before the
  listing, after each fetch batch and after a confirmation that found something gone.
- Token: `updated` plus a hash of the comment total, the listed comments' ids and `updated`, and
  the attachment ids.
- Cloud: `search/jql` pages; a truncation warning fails the listing, and any warning keeps a
  confirmation chunk. `issue/bulkfetch` (100 a request) for fetch and confirmation: a not-found
  key is silently absent; `issueErrors` name ids only, so unresolved keys are asked again singly.
- Server/DC: `POST search` to the first empty page; a `key in` batch is split on 400, 500, 502,
  504 or a read timeout. Confirmation reads each key (only Jira's own 404 or another key means
  gone), then a control query `id in` (an unindexed id is kept); an issue only the stored query
  misses is gone after `MIN_ABSENCE`.
- Comments past the embedded batch come from `issue/{key}/comment`; fewer than the reported
  total leaves the issue incomplete. Redirects are refused.
- The manifest stores and replays the query, the attachment setting and size limit, the chunk
  size and OCR, so config or env cannot change them on update.
