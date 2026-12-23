=== OPS-101 | Nightly backup of the ledger database runs past the maintenance window
@updated 2026-02-03T08:12:00.000+0000
The `pg_dump` job for the ledger database now takes 5h40m and is still running when the morning sort starts at 06:00. Dock scanners see lock waits while the dump holds its snapshot open.

Dump size doubled since December because the `entry_audit` table is never pruned.
--- comment mira
Switched to physical base backups with WAL archiving. The nightly job is down to 38 minutes and holds no long snapshot. Logical dumps only run on Sundays now.
=== OPS-118 | Conveyor PLC gateway loses heartbeat after switch firmware upgrade
@updated 2026-02-11T14:40:00.000+0000
Since the access switches in hall B moved to firmware 17.9 the PLC gateway drops its heartbeat every 20 to 30 minutes. The belt stops as designed, and an operator has to acknowledge the fault by hand.
--- comment tobias
Energy Efficient Ethernet was turned on by the new firmware. Disabled it on the PLC ports and the heartbeat has been stable for four days.
=== OPS-127 | Replace expiring TLS certificate on the scanner proxy
@updated 2026-03-01T10:05:00.000+0000
The certificate on scanproxy01 expires on 14 March. Handheld scanners pin the issuing CA, so the replacement has to come from the internal PKI and not from Let's Encrypt.

Steps: request the certificate from the internal CA, install it on both proxy nodes, reload the proxy one node at a time, check a handheld on each floor.
=== OPS-133 | Disk full on log host stops ingestion
@updated 2026-03-09T07:55:00.000+0000
loghost02 reached 100% on /var/log and rsyslog stopped accepting messages. We lost roughly two hours of dock controller logs.
--- comment mira
Root cause: logrotate had been failing since a syntax error landed in the nginx stanza. Fixed the stanza and added an alert at 80% usage.
=== OPS-140 | Label printers in hall C print blank labels in cold weather
@updated 2026-03-15T06:30:00.000+0000
On mornings below 4 degrees the thermal printers near the loading doors feed blank labels for the first half hour. Print jobs are reported as successful.
--- comment jonas
The print head needs a warm-up at low temperature. Raised darkness from 15 to 22 and scheduled a warm-up job at 05:15. No blanks since.
=== OPS-152 | VPN split tunnel breaks access to the carrier portal
@updated 2026-03-22T12:00:00.000+0000
People working from home cannot open the carrier portal while connected to the VPN. The portal only accepts requests from our office address range, and split tunnelling sends the traffic out through the home connection.

Workaround: add the portal network to the tunnelled routes.
=== OPS-160 | Increase ulimit for the courier gateway hosts
@updated 2026-04-02T09:20:00.000+0000
courier-gateway fails with `EMFILE: too many open files` during the evening peak. The hosts still run with the default limit of 1024 descriptors.
--- comment tobias
Set LimitNOFILE to 65536 in the unit file and rolled it out to all four hosts. Peak usage is about 9000 descriptors.
=== OPS-171 | Decommission the old FTP server used for customs manifests
@updated 2026-04-10T15:45:00.000+0000
ftp01 is the last plain FTP host in the network. Customs brokers have been asked to move to SFTP. Two brokers still upload manifests to the old server.

Blocked until both have confirmed the move.
=== OPS-188 | NTP drift on dock controllers causes out-of-order scan events
@updated 2026-04-24T11:11:00.000+0000
Scan events from docks 7 to 9 arrive with timestamps up to 90 seconds in the future. The controllers point at a time server that was retired in January.
--- comment mira
Repointed the controllers to the two internal time sources and added clock offset to the monitoring dashboard.
=== OPS-195 | Kafka broker rolling restart procedure needs a controlled shutdown
@updated 2026-05-06T13:30:00.000+0000
During the last patch round a broker was killed instead of drained, and tracking events were delayed for 25 minutes while partitions elected new leaders.

Wait for under-replicated partitions to return to zero before moving on to the next broker.
=== OPS-204 | Grant read-only access to the warehouse replica for finance
@updated 2026-05-18T08:00:00.000+0000
Finance needs to run their month-end queries against the replica rather than the primary. Create the role `finance_ro` with select on the reporting schema only. Access has to be renewed every six months.
=== OPS-219 | UPS battery test failed in server room 2
@updated 2026-06-01T07:20:00.000+0000
The scheduled self test reported 6 minutes of runtime at the current load. The requirement is 15 minutes so that the generator can start. Replacement battery modules are ordered, delivery in week 25.
