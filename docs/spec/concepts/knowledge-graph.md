---
type: concept
updated: 2026-12-27
---

# Knowledge Graph

Direction, not yet shipped — see [Vision](vision.md).

| Feature | Status | Description |
|---------|--------|-------------|
| Structural graph edges | 📋 Planned | Relationships derived from existing source structure — no LLM required (doc→chunk hierarchy, code imports, issue/PR links, commit→file) |
| Graph-aware retrieval | 📋 Planned | Follow a search hit to its linked nodes, alongside vector search — not a replacement for it |
| Cross-source merge | 📋 Planned | Unify multiple collections (code, docs, issues, git history, connected repos, lessons) into one graph per project |
| Local-model-driven merging | 📋 Planned | Optional richer entity/relation extraction via a local model (e.g. Ollama) — additive on top of the structural graph, never required |

## First slice

Follow links people already recorded, before inferring any. An edge exists only when a
source states it, and it keeps the field or text it came from.

| Edge | Where it comes from | Missing today |
|------|---------------------|---------------|
| PR closes issue | GitHub closing references | Connector does not fetch them |
| PR or commit touches file | PR changed files, Git history | PR changed files not fetched; local Git history ([#355](https://github.com/LennardZuendorf/indexed/issues/355)) links a search hit to its commits at search time, but no edge is stored |
| Commit, PR, issue or page mentions a ticket | `#123`, `ABC-123`, pasted URLs | Kept as chunk text; only a history hit resolves a commit's `#N` to an issue or PR in the same search |
| Page links to page, ticket or file | Confluence, Outline and Notion links | Kept only as chunk text |

Rules: an edge may cross collections, and its target must be in the request's scope. A
reference whose target is not indexed is shown as unresolved. Updating or removing a
document updates its edges in the same run. No model is required.

**Done when** a hit on a file leads to the PR that changed it and the ticket that explains
why, across two collections, with a source link on every step
([#148](https://github.com/LennardZuendorf/indexed/issues/148)). Ranking by links ([#206](https://github.com/LennardZuendorf/indexed/issues/206)) and a visual view
([#207](https://github.com/LennardZuendorf/indexed/issues/207)) come after that is shown to help.
