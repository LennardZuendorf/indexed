# Search and reference lifecycle

Search first resolves the request workspace and leases the current index generation.
A response reads ranked matches and supporting passages from that leased generation.

## Publication

Publication switches the active pointer for subsequent searches. An in-flight lease
keeps the previous generation alive until that search returns its response.

## Opening a reference

Reject references from outside the request workspace before opening stored text.
In an authorized workspace, return a stale result if the referenced text digest cannot be verified.

## Maintenance

An operator may keep old generations for debugging. Retention does not grant another
workspace access to those generations.
