---
name: index-use
description: Search this codebase by meaning with the indexed MCP server instead of shell grep/rg — for "where is X handled", "find retry logic", "how does Y work". Fall back to rg/grep only for exact strings or paths outside the index.
---

# index-use

The `indexed` MCP server answers questions by meaning, so it finds the right
file even when your wording differs; shell `grep`/`rg` only finds the exact text
you typed.

## Search

Call the server's `search` tool with a natural-language `query`. To search one
collection, call `search_collection` with `collection` and `query`. Your agent
may prefix the tool names (for example `mcp__indexed__search`); use the names in
your tool list.

## Work with the result

1. Hits are grouped per document and ranked by `relevance` (higher is better,
   comparable across collections). `score` is engine-internal.
2. `locator` says where the hit sits. For `line_span`, `start_line`/`end_line`
   are 1-based and inclusive — open the file around that span before editing.
3. Confirm in the file that the code matches the question. Answer or edit from
   the file, not from the snippet.

## Result shape

A successful call returns `schema: "indexed.search/1"` with `counts`,
`collections`, `collection_errors` and `documents[]`. An `error` string with no
`schema` means the search failed, not that nothing matched. A collection present
in `collections` but listed in `collection_errors` was searched with one option
skipped, so its rows are usable; a collection missing from `collections`
contributed nothing.

If nothing is indexed yet, use the `index-create` skill.
