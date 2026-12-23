---
type: tech
updated: 2026-12-23
applies: ["src/indexed/core/**", src/indexed/cli/composition.py]
---

# Core Facade & App Composition Root

**Core is consumed only through the facade `indexed.core.engine`** — `create` / `update` /
`search` / `expand` / `inspect` / `status` / `clear` / `collection_exists` (+ the shared
models). v2 is the only engine behind it. Existing collections are classified by the
manifest's `version` marker; a manifest without one is a v1 collection
([Engine Selection](app/app-engine-selection.md)).

- `create` / `update` refuse a v1 collection or an unknown version and leave it untouched.
- `search` reports it as a per-collection `{"error": <message>}` entry and answers from the
  other collections.
- `inspect` lists a v1 collection from its metadata, so the user can find and upgrade it.

Configuration writes to `core.engine` validate before dry-run; v2 resolvers
propagate validation errors only for their own namespaces. Migration reports
`backup_purged` only after verifying removal. CLI and MCP share relevance
conversion while retaining each result's true score kind; reranking redirects
third-party stdout diagnostics to stderr. These are the shipped issue #186
contracts, not instructions to reapply its retired implementation plan.
