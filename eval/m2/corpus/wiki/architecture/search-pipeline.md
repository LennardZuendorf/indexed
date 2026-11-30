# Search pipeline

Orbit answers one query from several collections and projects the matches into a
single ranked payload. The pipeline has four stages.

## Query embedding

The query is embedded with the same model that built each collection. A collection
built with a different model is skipped and reported, never compared on a scale it
does not share.

## Per-collection retrieval

`search_documents` asks every collection in the project scope for its nearest
chunks. Retrieval is per collection: a dense index, a cosine score and a fixed
candidate window. One collection failing does not blank the others; its error is
reported next to the healthy results.

## Fusion and ranking

Today the ranking is dense-only. Reciprocal rank fusion (`_rrf_fuse`, k = 60) is
implemented for the hybrid path but is not the default. A cross-encoder reranker
can rescore the candidate window when reranking is enabled.

## Payload projection

The CLI and the MCP server share one builder. Each document states its collection,
id, human label, label source and a locator for every hit. The renderer never
invents a path or a line span: the locator kind says what the source actually
knows.
