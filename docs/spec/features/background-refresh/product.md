---
type: feature-product
feature: background-refresh
sibling: tech.md
parent: ../../product.md
updated: 2026-12-27
---

# Feature: Background Refresh — Product

A running MCP server keeps remote sources reasonably current, and every result says when its
source was last refreshed. **Status:** IN PROGRESS. All requirements are built and tested against mocked APIs; live-tenant
checks are open ([plan.md](plan.md)). Issue
[#481](https://github.com/LennardZuendorf/indexed/issues/481).

**Parent:** [../../product.md](../../product.md)
**Architecture:** [tech.md](tech.md)
**Plan:** [plan.md](plan.md)

## Context

- **Serves:** milestone
  [Fresh and Connected Sources](https://github.com/LennardZuendorf/indexed/milestone/19).
- **Constrained-by:** search stays read-only, and local unless a remote backend is
  opted in; one global collection store; secrets never in TOML; no separate daemon.

Local folders can already refresh while MCP runs ([file-watcher](../file-watcher/product.md)).
Without this feature, Jira, Confluence, Outline, Notion and GitHub go stale until someone runs
`indexed index update`, and an agent is not told how old its evidence is.

## Scope

| | |
|---|---|
| **Owns** | partial updates and deletion detection for every remote connector, the refresh scheduler and worker, refresh state, `[mcp] refresh_*`, the `refresh` key of `[sources]`, `refreshed_at` in search and expand payloads |
| **Does not own** | local-folder watching; `indexed init` and source declarations (project-init); webhooks; Git triggers or staleness ([#67](https://github.com/LennardZuendorf/indexed/issues/67), [#146](https://github.com/LennardZuendorf/indexed/issues/146)); refreshing from LSP or one-shot CLI commands |

## Requirements

### Requirement: Opt-in (R1)

The system SHALL refresh nothing until `[mcp] refresh_enabled = true` in a person's own
configuration (global config or environment). A repository file, `indexed.toml` or a local
`.indexed/config.toml`, MUST NOT turn it on, because a refresh spends that person's token and
API quota.

#### Scenario: Off by default

- **Given** no `refresh_enabled` setting
- **When** an MCP server serves searches
- **Then** it starts no refresh process and sends no request to any source

### Requirement: Interval per source (R2)

The system SHALL use the source's `refresh` value (`"30m"`, `"6h"`, `"off"`), else
`[mcp] refresh_interval`, else one hour. Under five minutes MUST be refused. The
committed value MUST NOT turn refreshing on (R1). A
collection two repositories select takes the shortest interval the server has seen.

#### Scenario: A repository sets the pace

- **Given** refreshing is on and a source declares `refresh = "30m"`
- **When** 30 minutes pass after its last refresh
- **Then** the server refreshes it

### Requirement: What is refreshed (R3)

The system SHALL refresh every remote collection in the scope of a repository the server has
served, declared there or selected with `[collections] use`.

#### Scenario: A borrowed collection

- **Given** a repository selects a wiki another repository declares
- **When** the server serves that repository
- **Then** the wiki is refreshed at the default interval

### Requirement: One writer (R4)

The system MUST have one writer per collection across all server processes and the CLI, and
several servers MUST NOT each refresh the same collection.

#### Scenario: Two servers

- **Given** two servers share a store and a collection is due
- **When** both notice
- **Then** the source is fetched once

### Requirement: Incremental only (R5)

The system MUST NOT refresh automatically a source it cannot update partially, and status
SHALL say why. With R9 and R10 every connector can; the one exception is a Confluence
collection built before its attachment setting was stored.

#### Scenario: Older Confluence collection

- **Given** a Confluence collection that does not record its attachment setting
- **When** it would be due
- **Then** nothing is fetched and status says to rebuild it

### Requirement: Failure keeps the old index (R6)

A failed or partial fetch MUST publish nothing. One exception: an attachment the source
refuses (403, 404), or that is oversize or unreadable, is left out of its document. Retries SHALL back off, up to 24 hours, and
`inspect` and the MCP status resource SHALL show the error, failure count and next attempt.

#### Scenario: Revoked token

- **Given** a token stops working
- **When** a refresh runs
- **Then** search answers from the previous index and the failure is visible
- **And** restoring the token recovers without a restart

### Requirement: Search never waits (R7)

Search MUST NOT wait for a refresh to fetch or embed, or fail because one is publishing. It
MAY wait for a publication's two renames, and for another reader's load ahead of one.
On Windows this holds no better than today.

#### Scenario: Search during publication

- **Given** a refresh is swapping in a new index
- **When** a search arrives
- **Then** it answers from the old or the new index, and no source is missing

### Requirement: Results carry their age (R8)

Each entry in a search payload's `sources`, and each `expand` result, SHALL carry
`refreshed_at`, whether or not refreshing is enabled.

#### Scenario: Age without opting in

- **Given** refreshing is off
- **When** a client searches
- **Then** each answering source states when it was last updated

### Requirement: Deletions are mirrored (R9)

An update, manual or automatic, SHALL remove every document the source no longer returns for
the collection's query, for every remote connector. Absence from a listing is only a
suspicion: each document MUST be confirmed gone before it is deleted, and anything
inconclusive is kept. It MUST NOT delete on a failed listing or with an unverified identity.
It MUST refuse, and say so, when the listing is empty and the index is not, when a configured
repository or Outline collection disappears, when any project or space holding at least 20
documents disappears, or when more than half of at least 20 documents would newly go.
*Pending* documents, which an earlier run asked about and kept, never cause a refusal by
themselves and are left out of the half comparison (new candidates against the documents that
are not pending). `index update <name> --allow-deletions` overrides the refusal for one named
collection, never the confirmation. Local folders keep today's rules.

#### Scenario: A deleted ticket

- **Given** an indexed Jira issue
- **When** it is deleted or leaves the query and the collection is updated
- **Then** search no longer returns it

#### Scenario: A broken token

- **Given** the source answers with nothing
- **When** the collection is updated
- **Then** nothing is deleted and the refusal is reported

### Requirement: Only changes are processed (R10)

An update SHALL fetch only documents that are new or changed, and re-embed only chunks whose
text changed.

#### Scenario: One paragraph edited

- **Given** a long page with one edited paragraph
- **When** the collection is updated
- **Then** one page is fetched and only the changed chunks are embedded

## User Experience

```toml
# ~/.indexed/config.toml
[mcp]
refresh_enabled = true

# indexed.toml
[sources.acme-issues]
type = "github"
repos = ["acme/api"]
refresh = "30m"
```

`refreshed_at` is when the collection was last brought in line with its source: additions,
edits and removals. A query with a moving window (`updated >= -30d`) drops documents as they
leave it.

## Non-Goals

Webhooks, a daemon.
