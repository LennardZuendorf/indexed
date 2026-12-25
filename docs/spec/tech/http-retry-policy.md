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

## Slack exception

`SlackReader` has its own loop in `_call`, because it needs Slack's `ok: false` error codes
and a longer budget. It still uses `TRANSIENT_HTTP_STATUS`. Retries: up to 10 attempts;
exponential backoff of 1, 2, 4 … capped at 60 s; a `Retry-After` header replaces the
backoff in full, up to 3600 s, and a longer one raises at once. Slack error codes
`ratelimited`, `internal_error`, `fatal_error`, `service_unavailable` and `request_timeout`
are transient, as are network errors. Anything else, such as 401 or `channel_not_found`,
raises at once. When the budget runs out, the reader raises and the run fails.
