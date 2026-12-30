---
type: hub
updated: 2026-12-30
---

# Plan

Root roadmap: whole-feature gates only, no unit-level backlog, no long-horizon wishlist. Features (what/why) are in [product.md](product.md); architecture is in [tech.md](tech.md).

## Where we are

- [Current status](concepts/current-status.md): Beta v0.4.0, API stabilizing.
- [Current focus](concepts/current-focus/README.md): recently delivered work, by feature.
- [Versioning strategy](concepts/versioning-strategy.md): MAJOR.MINOR.PATCH and what beta means.

## Next

Freshness, linked evidence and Slack are on `main`, unreleased
([project init](features/project-init/plan.md) is built). Reasons, open checks and issues are in [current focus](concepts/current-focus/current-focus-readiness.md).

## Sequence

- [Feature sequence](concepts/feature-sequence.md): binary whole-feature gates, features 1 to 27.
- [Delivered-feature detail](concepts/feature-sequence-detail.md): notes behind the rows.
- [Readiness milestones](concepts/readiness/README.md): six product-readiness milestones, their acceptance and their GitHub state.
- Feature folders (fallback layer; each needs a row here):

| Feature | Spec |
|---|---|
| background-refresh | [product](features/background-refresh/product.md), [plan](features/background-refresh/plan.md) |
| agent-plugins | [product](features/agent-plugins/product.md), [plan](features/agent-plugins/plan.md) |
| collection-registry | [product](features/collection-registry/product.md), [plan](features/collection-registry/plan.md) |
| expand-context | [product](features/expand-context/product.md), [plan](features/expand-context/plan.md) |
| file-watcher | [product](features/file-watcher/product.md), [plan](features/file-watcher/plan.md) |
| github-connector | [product](features/github-connector/product.md), [plan](features/github-connector/plan.md) |
| knowledge-graph | [product](features/knowledge-graph/product.md), [tech](features/knowledge-graph/tech.md), [plan](features/knowledge-graph/plan.md) |
| init-setup | [product](features/init-setup/product.md), [tech](features/init-setup/tech.md), [plan](features/init-setup/plan.md) |
| lsp-tier0 | [product](features/lsp-tier0/product.md), [plan](features/lsp-tier0/plan.md) |
| lsp-tier1 | [product](features/lsp-tier1/product.md) |
| pluggable-backends | [product](features/pluggable-backends/product.md), [plan](features/pluggable-backends/plan.md) |
| notion-connector | [product](features/notion-connector/product.md), [plan](features/notion-connector/plan.md) |
| mcp-request-scope | [product](features/mcp-request-scope/product.md), [plan](features/mcp-request-scope/plan.md) |
| project-init | [product](features/project-init/product.md), [plan](features/project-init/plan.md) |
| project-search | [product](features/project-search/product.md), [plan](features/project-search/plan.md) |
| retrieval-eval | [product](features/retrieval-eval/product.md), [plan](features/retrieval-eval/plan.md) |
| search-release-quality | [product](features/search-release-quality/product.md), [plan](features/search-release-quality/plan.md) |
| workspace-selection | [product](features/workspace-selection/product.md), [plan](features/workspace-selection/plan.md) |

## Decisions

- [Decision log](decisions/README.md): dated planning decisions, features 14 to 18 and earlier.
- [Open questions](questions/README.md): product and technical.
