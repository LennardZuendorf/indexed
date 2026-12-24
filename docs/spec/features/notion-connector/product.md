---
type: feature-product
feature: notion-connector
sibling: tech.md
parent: ../../product.md
updated: 2026-12-24
---

# Feature: Notion Connector — Product

**Tech:** [tech.md](tech.md) · **Plan:** [plan.md](plan.md) · **Issue:** [#91](https://github.com/LennardZuendorf/indexed/issues/91)

**Status:** PROPOSED. The design and plan await approval; no code yet.

## Intent

A question answered only in Notion returns that page with a working link. A second
`index update` fetches only what changed, and pages deleted or unshared in Notion leave
the index.

**Not in scope:** inline (block) comments, database descriptions, OAuth, background
refresh (#481), building declared sources (#476 slice 2), resolving links into a graph
(#148).

## Choosing what is indexed

Outline selects collections and Confluence selects with a CQL `query`. Notion's units are
page trees and databases, and its query language is the data source filter.

```toml
[sources.acme-notion]                  # in indexed.toml
type = "notion"
pages = ["<id or URL>"]                # these pages and everything under them
databases = ["<id or URL>"]            # every row of these, with its subpages
exclude = ["<id or URL>"]              # drop a page tree or a database

[sources.acme-notion.database_filters."<database id>"]
property = "Status"                    # Notion filter object, passed through
status = { does_not_equal = "Draft" }
```

| Rule | Behaviour |
|---|---|
| No `pages` and no `databases` | Everything shared with the integration, as Outline does without `collection_ids` |
| Either is set | The union of both, nothing else |
| `exclude` | Wins over any include, at any depth |
| `database_filters` | Narrows a database already in scope; a row that fails takes its subpages with it. It never includes one |
| Id | Page, database or data source, as id or URL; a database covers all its data sources |

A row that stops matching leaves the index on the next update. A listed id that is missing,
trashed or not shared, a filter for a database outside the scope, and a filter Notion
rejects all abort and name the id, so a mistake cannot silently shrink an index.

## Declaring and creating

`indexed index create notion --collection <name> [--page-id ID]... [--database-id ID]...
[--exclude-id ID]... [--token T]`. Filters are set in `indexed.toml` or `config.toml`
(`[sources.notion.database_filters."<id>"]`), as they do not fit a flag.

Other settings mirror Outline and Confluence: `include_attachments` (true),
`include_comments` (true), `ocr_enabled` (true), `max_attachment_size_mb` (10),
`max_chunk_tokens` (512), `batch_size` (100), `max_concurrent_requests` (3). All of them
and the selection are stored in the manifest's `reader` block and replayed by `update`.

The token is `NOTION_TOKEN` (environment or `.env`, never TOML); a missing one prompts on
a terminal, as Outline does.

The issue's `[notion]` table, `root_page_ids` and `INDEXED__notion__token` do not match how
sources are configured today (`[sources.<type>]`, one `<TYPE>_TOKEN` variable) and are
replaced as above. `INDEXED__sources__notion__token` works through normal precedence.

## Context

Serves:

- [Product](../../product.md): docs and wikis become searchable collections, locally.
- [Indexing](../../areas/indexing.md): Notion is planned; this ships it.
- [Knowledge graph](../../concepts/knowledge-graph.md) (#148): recorded links, kept
  with the field they came from.
- [Project init](../../features/project-init/product.md) (#476): sources are declared
  in `indexed.toml`.

Constrained by:

- [Connector protocol](../../tech/connectors/connectors-protocol.md): core sees only
  `reader`, `converter` and `ConnectorRun`.
- [Dependency direction](../../tech/dependency-direction.md): no `core` edge.
- [HTTP retry policy](../../tech/http-retry-policy.md): one shared retry helper.
- Lessons: a capped fetch is stated or paged past; every accepted option is replayed by
  `update`; every registered connector has eval cases.

## Decisions for Lennard

| Decision | Recommendation |
|---|---|
| Approve this design and the plan | Yes |
| Implementation mode | `self`: one agent, the tasks share one fake API |
| Add `notion-client` | Yes, the issue names it |
| `NOTION_TOKEN` and `[sources.notion]` instead of the issue's examples | Yes |
| Page-level comments only, not inline ones | Yes: inline comments cost one request per block |
| Live check before merge | Share a test page tree and database with an integration and set `NOTION_TOKEN` |
