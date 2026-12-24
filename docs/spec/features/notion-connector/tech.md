---
type: feature-tech
feature: notion-connector
sibling: product.md
parent: ../../tech.md
updated: 2026-12-24
---

# Feature: Notion Connector — Tech

**Product:** [product.md](product.md) · **Plan:** [plan.md](plan.md)

## Approaches

| Question | Chosen | Rejected, and why |
|---|---|---|
| Page content | `GET /v1/pages/{id}/markdown`: one request per page, headings, lists, toggles and tables already Markdown | Block tree: one request per nested block against 180 requests a minute on most plans, and our own Markdown renderer to maintain |
| What exists now | Search, plus every data source queried for its rows, plus child pages seen in content, plus every page already indexed | Search alone: Notion says it is not a complete inventory and lags behind trash and sharing |
| Choosing what to index | Include pages and databases, exclude, and filter rows with Notion's own filter object, the counterpart of Confluence's `query` | One flat root list: cannot drop a subtree or narrow a database. Our own query language: a second thing to learn and translate |
| Client | `notion-client` 3.x (depends only on `httpx`), as the issue asks, lazy-imported | Raw `httpx`: no new dependency, but we would own pagination shapes and error codes |

## Documents

One document per page; a database row is a page. Id is the page UUID, url is the page's
`url` from the API. Data sources are containers, not documents.

- Header chunk: title, parent path, parent link, and properties as `Name: value` lines.
  Relations show the target's title and link. A relation cut off at 25 entries is paged
  to the end.
- Body chunks: the page Markdown through `ParsingModule`, the bounded fallback included.
  Notion's tags (`<page>`, `<database>`, `<mention>`, `<bookmark>`, `<embed>`, `<unknown>`)
  are first rewritten as ordinary `[title](url)` links. The chunker drops tag attributes,
  and a paragraph of self-closing tags altogether.
- Truncated Markdown: fetch each `unknown_block_ids` subtree. One that answers
  `object_not_found` is unshared content and is skipped.
- Link previews render as `<unknown>`: retrieve that block and put its URL in the text.
- Attachments: files, PDFs and images in the page are downloaded and parsed, as Outline
  does. The download carries no Notion token and respects the size limit. The text shows
  the file name, never the signed URL, which changes on every fetch.
- Comments: page-level comments become chunks, as Confluence does. Without the
  integration's read-comments capability, warn once and index without them.

## Links for #148

The header chunk's metadata carries
`links: [{"url", "via", "kind", "ref"}]`:

| Field | Values |
|---|---|
| `via` | `body`, `parent`, `property:<name>` |
| `kind` | `notion_page`, `notion_database`, `github_issue`, `github_pr`, `url` |
| `ref` | page id, `owner/repo#n`, or absent |

Every link in the field also appears in the indexed text. Update skips a document whose
text hash is unchanged, so a link stored only in metadata could go stale.

## Incremental update

`from_manifest` builds the inventory, compares it with `notion_state.json` in the
collection directory and returns the deletions. Only new and changed pages have their
content fetched.

```text
inventory = search(pages) + rows(data sources, filtered) + child pages in state
for id in state but not in inventory: GET /v1/pages/{id}
    object_not_found or in_trash -> delete
    otherwise                    -> keep, compare as usual
out of scope or filtered out     -> delete
changed = new, or last_edited_time differs, or edited within 2 minutes of the last sync,
          or the title of an ancestor or relation target differs
```

The two-minute window covers a second edit inside one timestamp step; the content hash
stops it re-embedding unchanged text.

A header repeats other pages' titles, and renaming those does not touch this page. So a
rename refetches the pages that show the old title, including all descendants of a renamed
parent. Links to other pages use the id form of the URL, which a rename does not change.

State holds, per page: `last_edited_time`, parent, child ids, and the titles its header
shows. It is written after the collection swap. A page that failed to fetch keeps its old entry, so it is retried.

## Nothing is deleted on doubt

- A failed search or data source query aborts the update; the old index stays.
- A filtered database query that hits Notion's result limit deletes no row of it.
- Only `object_not_found` or `in_trash` means gone. `401` and `403` abort, except on
  comments.
- If every indexed page looks gone and the inventory is empty, abort and say to check the
  token or remove the collection.
- Missing state on update is an error that says to create the collection again. Without
  it, removed pages could never be detected. The swap drops the old state file, so a crash
  between swap and write lands here. That is accepted rather than changing core.

## Limits

- Requests run one at a time, with up to six attempts, through `utils/retry.py`. It gains
  `529`, as a transient status and in the `Retry-After` branch that now handles `429`
  only. SDK errors are mapped to `status_code` and `response` for it. The SDK's own retry
  is off.
- A page that still fails is named in a warning with a count. A rate limit that outlasts
  the retries aborts the run; it never shortens it silently.
- A data source query that reports `query_result_limit_reached` warns with the database.
- `Notion-Version` is pinned to `2026-03-11`, with `markdown_version=v2`.

## Code shape

The same layout as `connectors/outline/`:

| File | Role |
|---|---|
| `connector.py` | `META`, `config_spec`, `from_config`, `from_manifest` with config overlays |
| `schema.py` | `NotionConfig` |
| `notion_document_reader.py` | Listing, selection, windowed concurrent fetch, attachments, retry |
| `notion_document_converter.py` | Markdown, properties, links, attachments and comments to chunks |
| `notion_state.py` | Per-page state and the diff |

`notion_state.py` is the one addition. Outline and Confluence update with a modified-since
cutoff, which cannot see a removed page; the issue requires removals.

Shared files get one entry each: registry and package export, `SourceConfig.type`, config
registration in `cli/composition.py` (two lines), the `create` subcommand and its options,
credentials, source label, `SOURCE_KEYS` and `CREDENTIAL_ENV_VARS`, the eval mock and
cases, `notion-client` in `pyproject.toml` and `uv.lock`. The size gate allows 2,500
source and 3,300 test lines over `main`.

## Testing

Unit and characterization tests run against a fake Notion API at the HTTP transport. One
create-then-update test proves: only the edited page is fetched again, a trashed page and
an unshared page disappear, and a page search omits but Notion still serves stays.

**Unverified until a live token is used:** whether editing nested content always moves the
page's `last_edited_time` (and whether a new comment does), how `<page>`, `<mention>` and link mentions look in real
Markdown, which `url` a `<unknown>` link preview carries, and the acceptance question
against a real workspace.
