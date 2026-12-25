---
type: feature-product
feature: cli-experience
sibling: tech.md
parent: ../../product.md
updated: 2026-12-24
---

# Feature: CLI Experience — Product

**Tech:** [tech.md](tech.md) · **Plan:** [plan.md](plan.md)

**Status:** IN REVIEW. Units 1–4 and 7 are built here (R1, R2, R4, R5); nothing is merged.
R3, the machine envelope, is delivered by the stacked branch `claude/cli-experience`.

## Context

Serves: [UX principles](../../concepts/ux-principles.md), developer experience and composability.
Issues [#429](https://github.com/LennardZuendorf/indexed/issues/429),
[#111](https://github.com/LennardZuendorf/indexed/issues/111),
[#174](https://github.com/LennardZuendorf/indexed/issues/174); uses the boundary asked for in
[#119](https://github.com/LennardZuendorf/indexed/issues/119).

Constrained-by: [search result contract](../../tech/app/app-search-result-contract.md),
[output formats](../../concepts/output-formats.md), [Rich UI patterns](../../tech/app/app-rich-ui-patterns.md).
The rebrand ([#424](https://github.com/LennardZuendorf/indexed/issues/424)) is not redone.

## Problem

- A search hit is named by its file, its section and location take separate lines, the path
  is absolute, query words are not marked, and only hit 1 gets an `expand` command.
- Machine output differs per command. Search has `indexed.search/1`; other commands print
  unversioned JSON or human text, and errors have no codes.
- Several commands stop with a usage error until the whole command is typed.

## Requirements

### Requirement: Search output is readable at a glance (R1)

The human view SHALL name each hit by its section, then collection, relative path and
locator, show an excerpt around the query words, and end with the next command.

#### Scenario: a terminal
- Given a collection with a matching heading
- When `index search "where are secrets stored"` runs on a terminal
- Then hit 1 shows section, relevance, relative path and an excerpt with query words bold

#### Scenario: no colour, no braille, or piped
- Given `NO_COLOR`, an ASCII stream or a pipe
- When the same search runs
- Then the result layout is the same, with an ASCII meter and gutter on an ASCII stream or pipe

### Requirement: Hits can be browsed (R2)

`index search -i` SHALL let a person pick a hit and expand it, open it, print its reference
or search again. Without `-i`, search SHALL never wait for input.

#### Scenario: `-i` without a terminal
- Given a pipe
- When `index search q -i` runs
- Then it exits 2 and names the reason

### Requirement: One versioned machine envelope (R3)

Not in this branch; delivered by the stacked branch.

With `--output json` or `INDEXED_OUTPUT=json`, every command that does not speak a protocol
on stdout SHALL print `indexed.cli/1` documents only, including for errors.

#### Scenario: unknown collection
- Given no collection `jira`
- When `indexed --output json index search q -c jira` runs
- Then stdout is one envelope with `ok: false`, code `collection_not_found` and a hint

#### Scenario: old consumers
- Given a script using `--json` or `--simple-output`
- When it runs after this change
- Then keys and exit codes are unchanged, and MCP payloads are unchanged

### Requirement: A person is asked for what is missing (R4)

On a terminal, the commands in [tech.md](tech.md)'s prompt table SHALL prompt or offer a
list instead of failing for a missing argument. `index create` with no source SHALL guide source, fields, name and review, then
print the equivalent command without secrets.

#### Scenario: bare remove
- Given three collections on a terminal
- When `index remove` runs
- Then the person picks one and still confirms

#### Scenario: cancel
- Given any prompt
- When the person presses Ctrl+C
- Then nothing is written and the exit code is 130

### Requirement: Nothing prompts without a person (R5)

With no terminal on stdin or stdout, in CI, with `INDEXED_NO_INPUT`, or in any machine mode,
no command SHALL prompt. It SHALL fail and name the flag or variable that supplies the value.
Existing flags SHALL keep their meaning.

#### Scenario: overwrite from a script
- Given an existing collection and piped stdin
- When `index create files` runs without `--force`
- Then it exits non-zero, names `--force`, and leaves the collection as it was

## Behaviour changes

- Without a terminal, `index remove` and an overwriting `index create` no longer read a
  piped `y`. They need `--force`.
- Under `indexed.cli/1`, `index remove` needs `--force`. `--simple-output` keeps removing
  without it.

## Scope

| Owns | Does not own | Deferred |
|---|---|---|
| Human search view, prompts, wizards, `indexed.cli/1` | MCP payloads, ranking, connectors, the rebrand | A menu on bare `indexed`, a full-screen TUI |
