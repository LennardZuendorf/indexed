=== a1f0c2d4-0001-4000-8000-000000000001 | Runbook: Tracking events are delayed
@updated 2026-01-15T00:00:00Z
Use this when customers report that the parcel timeline is stale.

## Check

1. Open the consumer lag panel. Lag above 50,000 messages means the projection is behind.
2. Look for a rebalance loop in the consumer logs.

## Fix

Scale `tracking-projector` to 12 replicas. If a single partition is stuck, skip the poison message with `projector skip --partition N` and file a ticket.
=== a1f0c2d4-0002-4000-8000-000000000002 | Runbook: Roll back a bad release
@updated 2026-01-22T00:00:00Z
Rolling back is always allowed, you do not need approval.

1. Run `shipctl rollback <service>`; it restores the previous image and configuration.
2. Database migrations are not reverted. They are written so that the previous version keeps working.
3. Announce it in the incident channel.
=== a1f0c2d4-0003-4000-8000-000000000003 | Runbook: Failover to the standby database
@updated 2026-01-30T00:00:00Z
Only the incident commander may start a failover.

Confirm that replication lag is below 5 seconds, fence the old primary, then promote the standby with `pgctl promote`. Update the `db-primary` service record and restart the connection poolers. Expect two minutes of failed writes.
=== a1f0c2d4-0004-4000-8000-000000000004 | How we run incidents
@updated 2026-02-06T00:00:00Z
## Severity

SEV1 means parcels stop moving or money is wrong. SEV2 means one feature is down. SEV3 can wait until the next working day.

## Roles

The commander coordinates and does not debug. The scribe writes the timeline. The communicator updates the status page every 30 minutes.

## Afterwards

The review is blameless and happens within five working days.
=== a1f0c2d4-0005-4000-8000-000000000005 | Setting up your laptop
@updated 2026-02-16T00:00:00Z
Install the developer tools with `make bootstrap`. It installs the language runtimes, the container engine and the command line client. Ask your buddy for access to the package registry.

If the script stops at the certificate step, install the company root certificate first.
=== a1f0c2d4-0006-4000-8000-000000000006 | Writing a good pull request
@updated 2026-02-25T00:00:00Z
Keep it under 400 changed lines. Explain why the change is needed, not only what it does. Add a screenshot for visual changes. Reviews are answered within one working day.
=== a1f0c2d4-0007-4000-8000-000000000007 | Customer support tone of voice
@updated 2026-03-04T00:00:00Z
Say sorry once and then solve the problem. Avoid internal words such as manifest or sortation. Give a date instead of "soon". Never blame the courier.
=== a1f0c2d4-0008-4000-8000-000000000008 | Compensation for lost and damaged parcels
@updated 2026-03-13T00:00:00Z
A parcel counts as lost when there has been no scan for 7 days. Basic cover pays up to 50 EUR. Insured parcels are paid at the declared value once the customer sends the invoice.

Damage has to be reported within 48 hours with photos of the box and of the contents.
=== a1f0c2d4-0009-4000-8000-000000000009 | Interview process for engineers
@updated 2026-03-24T00:00:00Z
Four steps: a call with the hiring manager, a pairing session of 90 minutes, a system design conversation and a team lunch. We do not use take-home assignments. Candidates hear back within three days.
=== a1f0c2d4-0010-4000-8000-000000000010 | Runbook: Label service returns errors
@updated 2026-04-03T00:00:00Z
Symptoms: printers in the halls stop and the label queue grows.

If the log shows `ERR_ZPL_TEMPLATE_MISSING`, a carrier template was not published. Run `labels publish --carrier <name>`. If memory usage is above 90 percent, restart the renderer pods one by one.
=== a1f0c2d4-0011-4000-8000-000000000011 | Team rituals
@updated 2026-04-14T00:00:00Z
We plan on Monday, demo every second Thursday and hold a retrospective after the demo. Wednesday is free of meetings. Stand-up is written, not spoken, and is due by 10:00.
=== a1f0c2d4-0012-4000-8000-000000000012 | Carrier integration checklist
@updated 2026-05-08T00:00:00Z
Before a new carrier goes live: sandbox credentials work, the status codes are mapped, a label has been scanned at their depot, the pickup cut-off times are entered, and the invoice format is agreed with finance.

Map unknown status codes to `EXCEPTION` and never drop them.
