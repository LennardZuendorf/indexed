=== 88101 | Tracking API Architecture
@updated 2026-01-12T10:00:00.000Z
@path Engineering -> Architecture
## Overview

Scan events enter through Kafka and are folded into one parcel timeline per tracking number. The read side is served from a Redis projection, with Postgres as the source of truth.

## Consistency

The projection is usually less than two seconds behind. A client that needs the latest state can pass `consistency=strong`, which reads from Postgres.
=== 88102 | ADR 012: Use event sourcing for the ledger
@updated 2026-01-19T10:00:00.000Z
@path Engineering -> Decisions
## Context

Balances were updated in place and we could not explain how a balance came to be.

## Decision

Store immutable entries and derive balances from them. Corrections are new entries, never updates.

## Consequences

Reads need a snapshot table. Deleting personal data needs crypto shredding, because entries cannot be removed.
=== 88103 | ADR 015: Choose gRPC between internal services
@updated 2026-01-27T10:00:00.000Z
@path Engineering -> Decisions
Internal calls move from JSON over HTTP to gRPC. We gain typed contracts and streaming. Public endpoints stay on REST because partners cannot use generated clients.
=== 88104 | ADR 019: Reject a multi-region active-active setup
@updated 2026-02-04T10:00:00.000Z
@path Engineering -> Decisions
We considered running the platform in two regions at once. The dock hardware sits in one country and a regional outage stops the belts anyway, so the cost is not justified. We keep a warm standby with a recovery time of 30 minutes.
=== 88105 | Rate Limiting Design
@updated 2026-02-13T10:00:00.000Z
@path Engineering -> Architecture
Each API key gets a token bucket in Redis. The default is 50 requests per second with bursts up to 200. Rejected calls receive status 429 and a `Retry-After` header.

If Redis is unreachable the limiter lets calls through.
=== 88106 | Route Optimiser Model Notes
@updated 2026-02-24T10:00:00.000Z
@path Engineering -> Data Science
The optimiser solves a vehicle routing problem with time windows. A greedy insertion builds the first plan and a large neighbourhood search improves it for up to 40 seconds.

Adding live traffic reduced late deliveries by 11 percent in the pilot.
=== 88107 | Feature Flag Conventions
@updated 2026-03-05T10:00:00.000Z
@path Engineering -> Practices
Name flags `team.feature.purpose`. Every flag has an owner and an end date. A flag that is fully rolled out is removed from the code within two sprints. Do not nest flags.
--- comment noor
Kill switches are the exception: they have no end date, but they are tested every quarter.
=== 88108 | Service Ownership Map
@updated 2026-03-16T10:00:00.000Z
@path Engineering
| Service | Team | Contact channel |
| --- | --- | --- |
| tracking-api | Parcel Core | #parcel-core |
| courier-gateway | Last Mile | #last-mile |
| ledger | Money | #money |
| dock-scheduler | Yard | #yard |
=== 88109 | Mobile Scanner Offline Mode
@updated 2026-03-25T10:00:00.000Z
@path Engineering -> Architecture
The handheld app stores scans in SQLite while it has no connection. On reconnect it uploads them in order and the server drops duplicates by `scan_uuid`. The device keeps up to 5000 scans, and older ones are never overwritten: the app asks the user to find a network.
=== 88110 | API Versioning Policy
@updated 2026-04-06T10:00:00.000Z
@path Engineering -> Practices
Breaking changes need a new major version in the path. The previous version keeps working for twelve months. Partners are told by email and through the `Sunset` response header.
=== 88111 | Load Test Results for Peak Season
@updated 2026-04-21T10:00:00.000Z
@path Engineering -> Reports
The tracking API held 4,200 requests per second with a p99 of 180 ms. The first bottleneck was the Postgres connection pool, which ran out at 4,600 requests per second. The label service was not part of this test.
=== 88112 | Secrets Management
@updated 2026-05-11T10:00:00.000Z
@path Engineering -> Practices
Secrets live in Vault. Services log in with their Kubernetes service account and receive credentials that expire after one hour. Never commit a secret; if it happens, rotate it first and clean the history afterwards.
