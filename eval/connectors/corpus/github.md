=== harbor/courier-gateway#312 | Gateway leaks connections when the carrier closes the socket
@updated 2026-02-08T09:00:00Z
@labels bug, memory
When a carrier closes the socket in the middle of a response, the connection is never returned to the pool. After a few hours the pool is empty and every request waits.
--- comment kai
The `finally` block returned early on `ECONNRESET`. Released in 4.7.1.
=== harbor/courier-gateway#318 | Support carriers that only offer SOAP
@updated 2026-02-14T09:00:00Z
@labels enhancement
Two regional carriers have no JSON interface. We need an adapter that builds the XML envelope and maps faults to our error type.
=== harbor/courier-gateway#325 | Retry storm after a carrier outage
@updated 2026-02-27T09:00:00Z
@labels bug
When a carrier comes back after an outage, all queued shipments are sent at once and we take it down again. Retries use a fixed delay of 5 seconds.
--- comment dana
Switched to exponential backoff with full jitter and a circuit breaker that lets 5 probe requests through.
=== harbor/courier-gateway#331 | Tracking numbers with a leading zero are truncated
@updated 2026-03-06T09:00:00Z
@labels bug, data-loss
`parseTrackingNumber()` converts the value to a number, so 0045127 becomes 45127 and the lookup fails. Keep tracking numbers as strings everywhere.
=== harbor/courier-gateway#337 | Drop support for Node 18
@updated 2026-03-17T09:00:00Z
@labels chore
Node 18 is end of life. Build and test on 20 and 22 only, and remove the fetch polyfill.
=== harbor/courier-gateway#344 | Add OpenTelemetry traces to outbound carrier calls
@updated 2026-03-29T09:00:00Z
@labels enhancement, observability
We cannot tell which carrier is slow. Create a span for each outbound call with the carrier name, the status code and the number of attempts.
=== harbor/courier-gateway#350 | Pickup window is wrong around daylight saving changes
@updated 2026-04-05T09:00:00Z
@labels bug
Pickups booked for the last Sunday of March were one hour late. The window is stored as a UTC offset and not as a time zone name.
--- comment kai
Windows now store the IANA zone, and the offset is worked out for the pickup date.
=== harbor/courier-gateway#356 | Flaky test: circuit breaker half-open state
@updated 2026-04-12T09:00:00Z
@labels tests
`breaker.spec.ts` fails about once in thirty runs. It relies on real timers. Use fake timers instead.
=== harbor/courier-gateway#363 | Return a clear error for unsupported destination countries
@updated 2026-04-26T09:00:00Z
@labels enhancement, good first issue
Today the carrier answers with a generic 400 and we pass it on. Check the destination against the carrier's country list before the call and answer with `DESTINATION_NOT_SERVED`.
=== harbor/courier-gateway#371 | Dependency update breaks PDF label rendering
@updated 2026-05-09T09:00:00Z
@labels bug, dependencies
Since pdfkit 0.15 the barcodes on PDF labels are blurry and cannot be scanned. Vector drawing was replaced by a bitmap.
--- comment dana
Pinned to 0.14.0 until upstream ships a fix.
=== harbor/courier-gateway!340 | Cache carrier price quotes for ten minutes
@updated 2026-03-21T09:00:00Z
@labels performance
Quotes for the same route, weight and size are cached for ten minutes. In production this removes about 70 percent of the quote calls. The cache key contains the customer contract, because prices differ per contract.
=== harbor/courier-gateway!358 | Validate webhook payloads with zod
@updated 2026-04-18T09:00:00Z
@labels refactor
Replaces the hand-written checks for incoming carrier webhooks with schemas. Unknown fields are logged and ignored; missing required fields are answered with 422.
