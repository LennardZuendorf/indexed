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

**Not in scope:** comments, files and images, database descriptions, OAuth, background
refresh (#481), building declared sources (#476 slice 2), resolving links into a graph
(#148).

## Declaring and creating

```toml
[sources.acme-notion]        # in indexed.toml
type = "notion"
root_page_ids = ["..."]      # optional: page, database or data source ids or URLs
```

`indexed index create notion --collection <name> [--root-page-id ID]... [--token T]`.
The token is `NOTION_TOKEN` (environment or `.env`, never TOML); a missing one prompts on
a terminal, as Outline does. Without roots, everything shared with the integration is
indexed. With roots, a page is in scope when it or an ancestor is a root. A root that is
missing, trashed or not shared aborts create and update and is named, so one lost root
cannot empty part of an index. The remedy is to create the collection again without it.

The issue's `[notion]` table and `INDEXED__notion__token` do not match how sources are
configured today (`[sources.<type>]`, one `<TYPE>_TOKEN` variable). This design follows
the code. `INDEXED__sources__notion__token` works through normal config precedence.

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
| Leave out comments and attachments | Yes, file a follow-up |
| Live check before merge | Share a test page tree and database with an integration and set `NOTION_TOKEN` |
