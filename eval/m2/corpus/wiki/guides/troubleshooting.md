# Troubleshooting

## Repeated HTTP 429 responses

The registry is rate limiting the sync. Orbit backs off exponentially with jitter
and shares one retry budget across the process. If 429s persist, lower
`sync.batch_size` and check that only one sync process is running.

## Proxy and model download failures

`orbit init` needs the embedding model. Behind a proxy, export `HTTPS_PROXY` and
`NO_PROXY` before running it. A failed download raises one error naming the cache
directory, so a partial download is never reported as success.

## Empty results after a reindex

If a search suddenly matches nothing after `orbit reindex`, inspect the collection:
a document count of zero means the build failed. A non-zero count with empty hits
means the query matched nothing, which is a normal outcome. On releases before
0.7.2, restart long-running MCP servers after a reindex.
