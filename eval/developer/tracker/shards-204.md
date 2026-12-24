# LennardZuendorf/shards#204 — docs(notes): v0.4.0 does not ship the bulk-delete confirm

https://github.com/LennardZuendorf/shards/pull/204
Updated 2026-12-07T19:53:11Z

The v0.4.0 body listed `#193` (bulk delete confirms with the count), but #193 missed the 19:42Z tag: `git show v0.4.0:apps/desktop/src/components/task/BulkBar.tsx:69` still calls `onClick={bulk.remove}`. Removal from the live release body and the repo page; the fix itself stays open as #193.
