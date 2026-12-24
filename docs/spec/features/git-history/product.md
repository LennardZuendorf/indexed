---
type: feature-product
feature: git-history
sibling: tech.md
parent: ../../product.md
updated: 2026-12-24
---

# Feature: Git History — Product

**Tech:** [tech.md](tech.md) · **Plan:** [plan.md](plan.md)

**Status:** design approved 2026-12-24, nothing built.
**Issue:** [#355](https://github.com/LennardZuendorf/indexed/issues/355). Feeds
[#148](https://github.com/LennardZuendorf/indexed/issues/148).

## Context

Serves: [M3 Git and development sources](../../concepts/readiness/m3-git-and-development-sources.md),
the history part of [knowledge graph](../../concepts/knowledge-graph.md)'s first slice.
Constrained-by: local-first processing, no model needed to record a link.

## Problem

The files source indexes what the code is now. Why it became that way is in commit
messages and diffs, which search cannot reach. A developer or agent needs to find the
commit that explains a change, open it at the right revision, and not mistake old text
for current code.

## Scope

| | |
|---|---|
| **Owns** | A `git` source type over one local repository: ref and bound selection, commit and bounded diff evidence, its update, the fields #148 reads, how a historical hit is identified and opened |
| **Does not own** | Cloning or fetching remotes ([#92](https://github.com/LennardZuendorf/indexed/issues/92)); ref-range or PR-scoped search ([#145](https://github.com/LennardZuendorf/indexed/issues/145)); searching the tree as it was ([#147](https://github.com/LennardZuendorf/indexed/issues/147)); building or following links ([#148](https://github.com/LennardZuendorf/indexed/issues/148)); files-source Git search options |
| **Deferred** | Declaring history in `indexed.toml` (a follow-up once [project-init](../project-init/product.md) is done), indexing tags as their own documents, submodule history, secret scanning of patch text |

## Requirements

### Requirement: Explicit selection (R1)

The system SHALL index one local repository from refs and bounds the collection records.
Without `--ref` it records the branch checked out at creation. Without bounds it takes the
newest 1000 commits. Later checkouts MUST NOT change the selection.

#### Scenario: Branch switch
- **Given** a collection created on `main`
- **When** the user checks out another branch and updates
- **Then** the collection still describes `main`

#### Scenario: Detached HEAD
- **Given** a detached checkout and no `--ref`
- **When** the user creates the collection
- **Then** creation fails and asks for `--ref`; `--ref HEAD` follows whatever HEAD is

### Requirement: Attributable commit evidence (R2)

Every document SHALL be one commit, identified by repository and full commit id, with
message, author, dates, parents and changed paths searchable, within stated limits; anything
left out of the searchable text MUST be stated on the commit.

#### Scenario: Find the reason
- **Given** an indexed repository
- **When** the user searches for why a behaviour changed
- **Then** a hit names the repository, commit, author, date and subject

### Requirement: Links as fields (R3)

Changed paths and the ticket, issue and PR references in a message SHALL be stored as
fields of their own, each reference with the text it came from and whether that was the
subject or the body. Nothing is resolved or guessed here.

#### Scenario: Read links without reindexing
- **Given** a message `fix(x): y (#412), closes ABC-7`
- **When** a consumer reads the stored commit
- **Then** it gets `#412` and `ABC-7` with their source text, and the changed paths

### Requirement: Bounded diff evidence (R4)

The system SHALL index patch text under fixed limits per file and per commit. Anything cut
or skipped (limit, binary, excluded file, merge, missing object) MUST be stated on the
commit, in its searchable text and in results.

#### Scenario: Large commit
- **Given** a commit touching 400 files
- **When** it is indexed
- **Then** changed paths are complete up to their cap, patches stop at the limit, and the
  commit says the diff is partial

### Requirement: Safe incremental update (R5)

`index update` SHALL add new commits and, in a complete repository, remove commits no longer
reachable from the recorded refs, and report both. A shallow repository removes nothing. A
Git failure or a missing ref MUST leave the collection unchanged and say why. An interrupted
update MUST NOT leave removed or replaced commits searchable after the next one.

#### Scenario: Rewritten ref
- **Given** an indexed branch that was rebased
- **When** the user updates
- **Then** the replaced commits are gone and the new ones are searchable

#### Scenario: Deleted branch
- **Given** a recorded ref that no longer exists
- **When** the user updates
- **Then** the command fails naming the ref, and search answers as before

### Requirement: Partial history is stated (R6)

Shallow history and applied bounds SHALL be reported as partial coverage. A commit at a
shallow boundary MUST NOT claim changed paths or a diff.

#### Scenario: Shallow clone
- **Given** a clone of depth 10
- **When** the user creates the collection
- **Then** it reports partial coverage, and the oldest commit does not appear to add every file

#### Scenario: Shallower reclone
- **Given** a full collection and a repository that is now shallow
- **When** the user updates
- **Then** commits the clone no longer holds are kept and reported as retained

### Requirement: Renames and deletions (R7)

A rename SHALL keep old and new path; a deletion SHALL keep the path and removed lines
within the limits.

#### Scenario: Deleted file
- **Given** a file removed by a commit
- **When** the user searches for its former content
- **Then** the hit is that commit, marked as a deletion of that path

### Requirement: History is not the current tree (R8)

A Git history hit SHALL be distinguishable from a current-file hit in CLI and MCP output,
and MUST NOT report line numbers that read as positions in today's file.

#### Scenario: Mixed search
- **Given** a files and a Git collection of one repository
- **When** both return a hit for the same function
- **Then** the historical one names its commit and source type

### Requirement: Open the cited revision (R9)

A hit SHALL carry what is needed to open its revision: repository, commit, path, changed
range, and a web link when the forge is known and the commit is on a remote branch at the
time of the search. A revision that cannot
be reached MUST be reported with the reason.

#### Scenario: Pushed after indexing
- **Given** a commit indexed before it was pushed, then pushed
- **When** it is returned by a search
- **Then** the hit carries the web link without an update

#### Scenario: Pruned commit
- **Given** an indexed commit that was rewritten and garbage-collected, before any update
- **When** it is returned by a search
- **Then** the hit says the revision is unavailable and why; the indexed evidence stays readable

### Requirement: Freshness (R10)

`inspect` and freshness-aware search SHALL report whether the recorded refs have moved
since the last successful update, and which tips were indexed.

#### Scenario: New commits
- **Given** commits added to a recorded ref
- **When** the user inspects the collection
- **Then** it reads stale and names the indexed tip

### Requirement: Local and safe (R11)

Indexing and search SHALL cause no network Git access, partial clones included, and run no
program configured by the repository.
Remote credentials MUST NOT be stored. Patch text of key and environment files is never
indexed, including where such a file was renamed to another name.

#### Scenario: Secret file in history
- **Given** a `.env` file committed and later removed
- **When** history is indexed
- **Then** its path is listed and none of its content is in the collection

## User Experience

```
$ indexed index create git --collection repo-history --path . --ref main
Indexed 342 commits of github.com/acme/app (main @ 1a2b3c4)

$ indexed index search "why retries were capped" --collection repo-history
  fix(http): cap retries (#412)      1a2b3c4 · A. Author · 2026-11-02
  src/http/retry.py · cap_retries
```
