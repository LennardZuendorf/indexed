---
type: tech
updated: 2026-12-24
applies: ["src/indexed/utils/**", "src/indexed/connectors/**"]
---

# HTTP Retry Policy

Transient HTTP statuses are centralized in `utils/retry.py`:

```python
TRANSIENT_HTTP_STATUS = frozenset({429, 500, 502, 503, 504, 529})
```

`execute_with_retry` re-raises immediately on non-transient HTTP errors (e.g. 404).
On `429` and `529` it waits at least the `Retry-After` seconds. The default is 3 attempts;
the Notion reader asks for 6 and turns its SDK's retry off.
An optional `max_delay` (used for attachment downloads) caps each wait; a longer
`Retry-After` gives up at once.

Connector readers use this helper — do not duplicate status-code tuples.
