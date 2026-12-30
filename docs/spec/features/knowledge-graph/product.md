---
type: feature-product
feature: knowledge-graph
sibling: tech.md
parent: ../../product.md
updated: 2026-12-30
---

# Feature: Knowledge Graph — Product

**Tech:** [tech.md](tech.md) · **Plan:** [plan.md](plan.md) ·
[#148](https://github.com/LennardZuendorf/indexed/issues/148)

**Status:** IN PROGRESS. Built; the measurement against the thresholds (R1) is pending;
not released.

## Context

**Serves:** [Linked Evidence](https://github.com/LennardZuendorf/indexed/milestone/20),
[knowledge graph first slice](../../concepts/knowledge-graph.md).
**Constrained-by:** recorded links only, proof on every link, no required model, local
processing, request scope, the four module edges, developer features stay opt-in.

## Problem

A search hit shows what code says, not which change and which ticket explain it.

## Scope

| Owns (stages 0 and 1) | Does not own | Later stages of #148 |
|---|---|---|
| Gold trails, questions, flat baseline, thresholds | Slack connector ([#479](https://github.com/LennardZuendorf/indexed/issues/479)) | Docs that name code |
| One trail, a bounded graph query, its visual export, LSP hover and open-graph | Ranking by links | Linked stubs in `search` and `expand` |
| Recorded references, incl. Slack permalinks and ticket keys | Code graph (symbols, calls) | Jira, Confluence, Outline link fields |

## Requirements

### Requirement: Measure first (R1)
The gold set, the flat-search baseline and the thresholds SHALL be committed before any
link code, and thresholds SHALL NOT change after results are seen.
#### Scenario: baseline

- **Given** the pinned snapshot
- **When** the flat-search baseline runs
- **Then** it reports per-question hits.

### Requirement: Proof on every link (R2)
Every shown link MUST carry its relation, the API field, git object or quoted text that
states it, and a source URL or commit.
#### Scenario: no guess

- **Given** a commit whose subject ends `(#12)` and no API record
- **When** it is followed
- **Then** the link reads `mentions`, never `merged_as`.

### Requirement: One trail across two collections (R3)
From a search reference or `file:line` in a managed code collection, a trail SHALL return
the commit that last changed the lines, the PR that delivered it and the issues it closes
or mentions, using a GitHub collection in the request's scope.
#### Scenario: complete

- **Given** PR 472 closing issue 470
- **When** a line it changed is followed
- **Then** commit, PR and issue are returned with one proof each.

### Requirement: Visible gaps (R4)
A missing hop MUST name its reason. An unindexed target SHALL be `unresolved`, several
candidates `ambiguous`; neither is followed or filled in.
#### Scenario: out of scope

- **Given** an indexed issue outside the request's scope
- **When** a trail reaches it
- **Then** it is reported exactly as an unindexed one.

### Requirement: Any text is a reference source (R5)
Ticket keys, `#123`, GitHub URLs and Slack permalinks in any source text SHALL be stored
as recorded references and resolve without re-reading the source once the target is indexed.
#### Scenario: Slack later

- **Given** a stored Slack permalink
- **When** a thread holding that message is indexed
- **Then** the same stored reference resolves.

### Requirement: Links follow updates (R6)
Update and removal SHALL change a document's references in the same swap. An incrementally
updated store MUST equal a fresh build, except for documents a source cannot report as deleted.
#### Scenario: old collection

- **Given** a collection built before links
- **When** a trail is requested
- **Then** it says links are not built and names the rebuild command, never "no link".

### Requirement: Query the graph (R7)
From any node, CLI and MCP SHALL return its neighbourhood with a depth, relation and size
limit, every edge with its proof, and say when a limit cut the result.

A caller SHALL be able to start from a file, walk incoming or outgoing
edges and constrain the walk to matching nodes. An overview SHALL support
the same selection across authorized collections.

#### Scenario: find a module’s importers

- **Given** two Python files importing a module and one excluded folder
- **When** an agent requests incoming imports with that folder excluded
- **Then** only matching importers appear with a source locator and quote.

#### Scenario: from an issue

- **Given** an indexed issue that two PRs mention
- **When** its neighbourhood is requested at depth 1
- **Then** both PRs are returned with their relation and quote.

### Requirement: See the graph (R8)
The same result SHALL be exportable as one HTML file that opens without a network and shows
the proof of a clicked edge.

`indexed graph open` SHALL open a filtered overview of the active collections.
Users can hide nodes with no visible connections and download the visible graph as JSON.

#### Scenario: offline view

- **Given** a neighbourhood with two relations between the same two nodes
- **When** it is exported and opened offline
- **Then** both edges are drawn, and indexed text is shown as text, never run as markup.

### Requirement: In the editor (R9)

LSP hover SHALL show the trail for the saved line under the cursor, and SHALL offer to open
its graph only where the editor can.

#### Scenario: hover

- **Given** a managed file whose line was delivered by a PR that closes an issue
- **When** the line is hovered
- **Then** the card links commit, PR and issue, and names any missing hop.
