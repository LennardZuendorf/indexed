# Reindex one collection

A full reindex rebuilds one collection without touching the others.

## Command

```bash
orbit reindex --collection wiki --wait
```

`--wait` blocks until the new index is swapped in. Without it the command returns
after the job is queued. The build happens aside and replaces the live collection
atomically, so a failed reindex leaves the previous index usable.

## Verify the document count

`orbit inspect --collection wiki --json` prints `documents`, `chunks` and the
manifest modification time. Compare `documents` with the number of files the
reader reported. A count of zero is a failed build, not an empty wiki.

## Long-running processes

Before 0.7.2 a running MCP server kept the old manifest in memory and served stale
hits after a reindex (issue #142). Current releases reload the manifest when its
modification time changes, so no restart is required.
