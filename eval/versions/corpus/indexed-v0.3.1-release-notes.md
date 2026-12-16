---
title: Indexed v0.3.1 release notes
created: 2026-12-07
updated: 2026-12-11
type: entity
tags: [project, delivery]
sources:
  - "GitHub release LennardZuendorf/indexed v0.3.1, published 2026-12-07T09:53:24Z, Latest, tag v0.3.1 — this page is the shipped body"
  - "repo LennardZuendorf/indexed tag v0.3.1 (commit b78306326a2a)"
confidence: high
---
# Indexed v0.3.1

## Highlights

Three fixes, one of them the reason this release exists.

### Agents can search

A client that does not answer MCP `roots/list` used to get no reply at all: the
server asked for scope, waited, and the call never came back. Hermes is such a
client, so `indexed install hermes` wrote a working config and then every search
hung — with no error to report.

Scope now resolves without asking the client:

```
--workspace  →  roots/list when the client answers  →  INDEXED_WORKSPACE
             →  nearest indexed.toml  →  a named error with the fix
```

The installer writes `INDEXED_WORKSPACE` into the server entry it creates, so
`indexed install <host>` produces a configuration that answers a question. An
unanswered roots request now falls through after 0.75 s instead of hanging.

Re-run `indexed install <host>` to pick up the env line.

### A blank query is an error

`indexed index search ""` returned the twenty nearest neighbours to nothing —
`counts: {documents: 20, hits: 48}`, exit 0, a result card whose excerpt was a file
path — and on the v2 engine it surfaced a `TypeError` as though the source had
failed. Both now fail with one wording on every surface: CLI exit 1, MCP an error
envelope. The guard sits at the engine facade, so every caller inherits it.

### The plugin reports its version

`.claude-plugin/plugin.json` said `0.2.0` while the package was `0.3.0`.

## Upgrading

Nothing to do beyond re-running `indexed install <host>` for the workspace line.

## Known issues

- No Git source connector yet.
- The search output redesign — locator card, relevance meter — is not in this release
  ([#429](https://github.com/LennardZuendorf/indexed/issues/429)).

[Full Changelog · `v0.3.0...v0.3.1`](https://github.com/LennardZuendorf/indexed/compare/v0.3.0...v0.3.1)

## See also

- [[entities/indexed]] — the project, its direction and its durable failure modes.
- [[entities/indexed-v0.3.0-release-notes]] — the previous release (nine-host installer).
- [[entities/indexed-v0.3.2-release-notes]] — the next release (the plugin actually works).
