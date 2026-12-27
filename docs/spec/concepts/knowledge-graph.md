---
type: concept
updated: 2026-12-27
---

# Knowledge Graph

Direction — see [Vision](vision.md). Stages 0 and 1 of the first slice are on `main`,
unreleased (latest release: v0.4.0).

| Feature | Status | Description |
|---------|--------|-------------|
| Structural graph edges | ◑ Partly built, unreleased | Relationships derived from existing source structure — no LLM required (doc→chunk hierarchy, code imports, issue/PR links, commit→file) |
| Graph-aware retrieval | 📋 Planned | Follow a search hit to its linked nodes, alongside vector search — not a replacement for it |
| Cross-source merge | ◑ Partly built, unreleased | Unify multiple collections (code, docs, issues, git history, connected repos, lessons) into one graph per project |
| Local-model-driven merging | 📋 Planned | Optional richer entity/relation extraction via a local model (e.g. Ollama) — additive on top of the structural graph, never required |

## First slice

Follow links people already recorded, before inferring any. An edge exists only when a
source states it, and it keeps the field or text it came from.

| Edge | Where it comes from | State on `main` |
|------|---------------------|---------------|
| PR closes issue | GitHub closing references | Recorded as `closes` |
| PR or commit touches file | PR changed files, Git history | PR changed files recorded as `changes_path` (one page; a cut list is flagged); local Git history ([#355](https://github.com/LennardZuendorf/indexed/issues/355)) is read at query time, not stored |
| Commit, PR, issue or page mentions a ticket | `#123`, `ABC-123`, pasted URLs | Recorded as `mentions` by files, Jira, Confluence, Outline, GitHub and Notion; Slack keeps links and ticket keys on chunks only |
| Page links to page, ticket or file | Confluence, Outline and Notion links | Recorded as `mentions` with their proof |

Rules: an edge may cross collections, and its target must be in the request's scope. A
reference whose target is not indexed is shown as unresolved. Updating or removing a
document updates its edges in the same run. No model is required.

**Done when** a hit on a file leads to the PR that changed it and the ticket that explains
why, across two collections, with a source link on every step.

## Stages

[#148](https://github.com/LennardZuendorf/indexed/issues/148) owns the whole graph, including
what was tracked separately before: ranking by links, a visual view, and the code graph with
its traversal. Ranking comes after links are shown to help.

Design of the first two stages (measure; one recorded trail, a graph query and its visual
export):
[features/knowledge-graph](../features/knowledge-graph/product.md).

**Later stage, not scheduled: walk the graph.** A person or a model starts at a search result,
sees where it is mentioned, and inspects the graph around it one step at a time.
