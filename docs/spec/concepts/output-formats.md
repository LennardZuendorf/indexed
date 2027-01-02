---
type: concept
updated: 2027-01-01
---

# Output Formats

| Format | Use Case | Example |
|--------|----------|---------|
| **Ranked passages** | Search by section, path and excerpt | Default for `index search` |
| **Table** | Structured comparison | `inspect` collections |
| **Compact** | Quick scanning | `index search --compact` lists ranked documents and scores |
| **JSON** | Scripting/piping | `--json` flag |
| **Machine envelope** | Every command, one schema | `--output json` / `INDEXED_OUTPUT=json` |

The envelope is `indexed.cli/1`; see
[CLI machine output](../tech/app/app-cli-machine-output.md). `--json`,
`--simple-output` and MCP payloads keep their own shapes.

## Search output (`indexed index search`)

The human view is a heading, ranked hits and the next command:

- **Heading:** query, collections, hit count (`N of M` when cut), the cap note
  and elapsed time.
- **Hit:** rank and section headings (else the document name), relevance to two
  decimals with an eight-cell meter; then collection, relative path and line span
  or page; then up to three rows of literal passage around the first query word,
  query words bold.
- **Next:** `indexed index expand <ref>` for hit 1 (with `--local` for a local
  store), then `-i to browse` and `-l N for more` where they apply. Without an
  expand command, a cut result prints the wider search instead. When the two do
  not fit on one line the wrapped line is that wider search as a command
  (`or indexed index search … -l N`), because a bare `-l N` under the expand
  command reads as one of its arguments.

Width stops at 100 columns; under 72 the score moves below the title. A pipe,
`NO_COLOR` or a stream that cannot encode the glyphs gets the same layout with
ASCII and no styling. `--compact` and `--no-content` list one row per document
without excerpts. `--verbose` adds the raw engine score with its scale, document
and match ids and commit rows.

`-i` picks a hit to expand, open, print its reference or search again. It exits
2 without a terminal or with machine output. Search without `-i` never waits for
input.

A document row in the compact and no-content views carries its best
**passage**: the identity chunk (`chunk 0`, whose text is only the file path)
never speaks for a document that also matched on content, so a filename match
cannot report a relevance its best passage does not have. A document matched
only by name still lists, on that chunk. Rows are ranked by that relevance
within their collection — rank 1 is the most relevant row — while collections
keep their own order and the per-collection `--limit` still applies. The
passage view caps differently: `--limit` there is a total across collections,
because its rows are passages rather than documents, and the heading prints
`N of M hits` so a capped page never reads as the whole answer.

A filled per-collection quota is named in **both** shapes. The fetch stops at
`--limit` documents per collection, so the size of the returned page is not the
number of documents that matched; when any collection returns exactly the cap,
the heading carries `top N per collection, more may match` in its dim detail.
It names the cap and never states a total the CLI cannot see. The notice names
the **fetch**, so it still appears when the relevance floor later removed one of
the fetched documents.

The evidence handle follows the same rule. A payload is held to a size ceiling,
and a broad `--limit` can return an answer whose documents and excerpts alone
fill it before a single `ref` is offered; then the payload carries
`refs: {admitted, omitted}` instead of returning hits that `expand` silently
cannot open. An answer that keeps every handle says nothing, so the ordinary
payload is byte-identical. A degradation a consumer cannot see is a lie by
omission, whichever field it hides in.

The passage view applies the same rule with the opposite risk: it prints one
row per matching passage, drops a document's identity chunk when that document
has a passage, and keeps a single identity-chunk row for a document whose only
match is its name — deleting that document would hide a hit the payload
returned and leave the heading counting fewer rows than `--json`. That row
prints `Matched by document name — no passage of this document contained the
query.` and keeps the relevance its own chunk carries, listed where that
relevance places it among the rows this view prints. Rank ordinals can differ
from the compact view — that one keeps a single row per document, this one
keeps every passage — but the number on the row is the same number.

## Inspect output (`indexed index inspect`)

The brief inventory shows collection, source type, document and chunk counts,
update time and freshness. On narrow terminals it stacks those facts below
each collection name. Detail and `--verbose` views show `Storage` for the
collection directory and read source facts from the manifest's `reader`.

| Row | Manifest field | Notes |
|-----|----------------|-------|
| `Source` | `reader.basePath` | Files collections. When the manifest records no source at all the detail says `Source` / `not recorded`. |
| `URL` | first of `reader.baseUrl`, `reader.graphqlUrl`, `reader.host` | Omitted when absent (Jira/Confluence/Outline; GitHub). |
| `Query` | `reader.query` | Omitted when absent (Jira JQL, Confluence CQL). |

The source rows use recorded fields. A Jira collection with a URL and query
shows those two rows. Long paths and queries remain intact and can wrap in the
terminal. Continuation lines in multiline values align below the value column.

`--simple-output` / `--json` emits one object per collection (an array for a
listing) with these keys, in addition to the pre-existing `source_type` and
`path`:

| Key | Meaning |
|-----|---------|
| `path` | Unchanged, byte-identical to before: the collection's **storage** directory. |
| `storage_path` | The same value as `path`, under an unambiguous name. |
| `source_path` | `reader.basePath`, or `null`. |
| `source_url` | first of `reader.baseUrl`/`graphqlUrl`/`host`, or `null`. |
| `source_query` | `reader.query`, or `null`. |

Source keys are **`null` when not recorded** — never `""`, never the storage
path. Both engines derive them from the same `reader` block through one shared
allowlist projection (`src/indexed/core/source_metadata.py`): only `basePath`,
the URL keys and `query` are ever surfaced; the rest of a connector's reader
config (`includePatterns`, `collectionIds`, …) stays out of the output and out
of the machine contract.
