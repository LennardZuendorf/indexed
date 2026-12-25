---
type: feature-product
feature: notion-connector
sibling: tech.md
parent: ../../product.md
updated: 2026-12-24
---

# Feature: Notion Connector — Product

**Tech:** [tech.md](tech.md) · **Plan:** [plan.md](plan.md) · **Issue:** [#91](https://github.com/LennardZuendorf/indexed/issues/91)

**Status:** IMPLEMENTED, awaiting a live-workspace check. Tests run against a fake Notion API
only; [tech.md](tech.md#testing) lists what that leaves unverified.

## Intent

A question answered only in Notion returns that page with a working link. A second
`index update` fetches only what changed, and pages deleted or unshared in Notion leave
the index.

**Not in scope:** inline (block) comments, database descriptions, OAuth, background
refresh (#481), resolving links into a graph (#148). Building declared sources is
[project-init](../project-init/product.md) (#476).

## Choosing what is indexed

Outline selects collections and Confluence selects with a CQL `query`. Notion's units are
page trees and databases, and its query language is the data source filter.

```toml
[sources.notion]                       # in config.toml; read by `index create`
pages = ["<id or URL>"]                # these pages and everything under them
databases = ["<id or URL>"]            # every row of these, with its subpages
exclude = ["<id or URL>"]              # drop a page tree or a database

[sources.notion.database_filters."<database id>"]
property = "Status"                    # Notion filter object, passed through
status = { does_not_equal = "Draft" }
```

| Rule | Behaviour |
|---|---|
| No `pages` and no `databases` | Everything shared with the integration |
| Either is set | The union of both, nothing else |
| `exclude` | Wins over any include, at any depth. An id that is missing, trashed or not shared aborts a create and warns on an update |
| `database_filters` | Narrows a database already in scope; a row that fails takes its subpages with it. It never includes one |
| Id | Page, database or data source, as id or URL; a database covers all its data sources |

## Creating

`indexed index create notion --collection <name> [--page-id ID]... [--database-id ID]...
[--exclude-id ID]... [--token T]`. A flag overrides the same key in `config.toml`. Filters
have no flag.

Other settings: `include_attachments` (true), `include_comments` (true), `ocr_enabled`
(true), `max_attachment_size_mb` (10), `max_chunk_tokens` (512), `batch_size` (100),
`max_concurrent_requests` (3). They and the selection are stored in the manifest's `reader`
block. `update` replays the manifest and takes only the token from configuration, so
changing the selection means creating the collection again.

## Requirements

### Requirement: Find a Notion page with a working link

The system SHALL index one document per Notion page or database row, whose URL is the
page's `url` from the API.

#### Scenario: A question answered only in Notion

- **Given** a shared page holds the only answer to a question
- **When** the user creates a Notion collection and searches it
- **Then** the page is returned with its Notion URL.

### Requirement: Update fetches only what changed

The system SHALL fetch content only for pages that are new or changed: edited since the
last run (or within 2 minutes of it), moved, showing a renamed ancestor or relation target,
or not fully fetched last time.

#### Scenario: Second update

- **Given** an indexed workspace where one page was edited since
- **When** the user runs `indexed index update <name>`
- **Then** only that page's content is fetched; listing requests still cover the workspace.

#### Scenario: A page is moved

- **Given** pages A > B > C > D
- **When** C is moved directly under A and the collection is updated
- **Then** C and D are fetched again, so neither keeps the old parent path.

### Requirement: Removed pages leave the index

The system SHALL delete a page on update when it is deleted, no longer shared, in the
trash, archived, excluded, outside the selection or filtered out, including through an
ancestor.

#### Scenario: Deleted, unshared, trashed or archived

- **Given** an indexed page
- **When** it, or a page or database above it, is trashed or archived, or the page is deleted or unshared, and the collection is updated
- **Then** the page is no longer in the index.

### Requirement: Nothing is deleted on doubt

The system MUST NOT delete a page only because a listing left it out, and MUST abort rather
than shrink an index on a failure that would hit every page. Mass deletions need
`--allow-deletions`.

#### Scenario: Search omits an indexed page

- **Given** search does not list an indexed page that Notion still serves
- **When** the collection is updated
- **Then** the page stays.

#### Scenario: The run cannot be trusted

- **Given** a rejected token, a forbidden or rate-limited listing that outlasts its retries, a lost network, a token of another workspace (only when Notion reported a workspace id at create), a database query cut off at Notion's result limit, or every indexed page gone with nothing else found
- **When** the collection is updated
- **Then** the update aborts and the old index stays.

### Requirement: Select what is indexed

The system SHALL accept `pages`, `databases`, `exclude` and `database_filters` with the
rules above, from `config.toml` on create.

#### Scenario: Filtered database

- **Given** a filter that rejects rows with status "Draft"
- **When** a row changes to "Draft" and the collection is updated
- **Then** the row and its subpages leave the index.

#### Scenario: A selection mistake

- **Given** an id in `pages` or `databases` that is missing, trashed or not shared, a filter outside the selection, or a filter Notion rejects
- **When** the collection is built or updated
- **Then** the run aborts and names the id.

#### Scenario: A mistyped exclude

- **Given** an `exclude` id that is missing, trashed or not shared
- **When** the collection is created
- **Then** the run aborts and names the id; an update warns and continues.

### Requirement: Keep links as fields

The system SHALL record each page's links in the metadata of its first chunk as
`links: [{url, via, kind, ref}]`, and include every such URL in the indexed text.

#### Scenario: A pull request link

- **Given** a page that links to a GitHub pull request
- **When** it is indexed
- **Then** `links` holds its URL with `kind = "github_pr"` and `ref = "owner/repo#n"`.

### Requirement: Token handling

The system SHALL read the token from `--token`, `NOTION_TOKEN` (environment or `.env`) or
`INDEXED__sources__notion__token`, prompt on a terminal when it is missing, and never write
it to TOML, the manifest, the state file or logs.

#### Scenario: Attachment download

- **Given** a page with a file
- **When** the file is downloaded
- **Then** the request carries no Notion token, and the signed URL is not indexed.

### Requirement: Declared like other sources

The system SHALL accept `[sources.<name>]` with `type = "notion"` in `indexed.toml`, with
optional `pages`, `databases`, `exclude` and `database_filters`, and refuse credential keys.

#### Scenario: A declared collection that is not built

- **Given** a Notion source declared in `indexed.toml` with no collection of that name
- **When** the workspace selection is read
- **Then** the name is in scope as not built, with `indexed index create notion` as remedy.

`indexed init` builds a missing declared Notion source from the declared keys
([project-init](../project-init/tech.md#indexed-init)). `index create` does not read them.

#### Scenario: A built collection and its declaration

- **Given** a Notion collection and a declared Notion source of the same name
- **When** `indexed init` compares them
- **Then** the same `pages`, `databases`, `exclude` and `database_filters` leave it alone,
  and any difference is a conflict.

## Context

Serves:

- [Product](../../product.md): docs and wikis become searchable collections, locally.
- [Indexing](../../areas/indexing.md): Notion is shipped by this feature.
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

## Decisions taken

| Question | Decision |
|---|---|
| Client | `notion-client`, as the issue names it |
| Configuration | `NOTION_TOKEN` and `[sources.notion]`, matching the other sources, instead of the issue's `[notion]`, `root_page_ids` and `INDEXED__notion__token` |
| Comments | Page-level only; inline comments cost one request per block |

Open: the live check. Share a test page tree and database with an integration and set
`NOTION_TOKEN`.
