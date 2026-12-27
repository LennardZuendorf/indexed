---
type: hub
updated: 2026-12-27
---

# Product

**indexed** builds a local, privacy-first knowledge base per project: code, docs, issues and wikis become searchable collections, across repositories, exposed to AI agents over MCP. Processing is local by default; remote embeddings and stores are opt-in. Status: [Beta v0.4.0](https://github.com/LennardZuendorf/indexed/releases/tag/v0.4.0).

Architecture is in [tech.md](tech.md), sequencing in [plan.md](plan.md), the interface language in [design.md](design.md).

## Direction

- [All concepts](concepts/README.md): vision, principles, output formats, delivery plan.
- [Product overview](concepts/product-overview.md): what indexed is and its core principle.
- [Vision](concepts/vision.md): why one index over many sources.
- [Non-goals](concepts/non-goals.md): what indexed deliberately is not.
- [Knowledge graph](concepts/knowledge-graph.md): linked evidence across sources; first slice built on `main`, unreleased.

## Areas

- [All areas](areas/README.md)
- [Indexing](areas/indexing.md): sources (files, Jira, Confluence, Outline, GitHub, Notion, Slack) and their status.
- [Search](areas/search.md): semantic search over one or all collections.
- [MCP integration](areas/mcp-integration.md): tools and resources for AI agents.
- [CLI](areas/cli.md): the `indexed` command groups.
- [Configuration](areas/configuration.md): config files, `.env` and overrides.

## Platform

- [Deployment modes](platform/deployment-modes.md): local (primary) and server (future).
- [All platform notes](platform/README.md)

## Flows

- [All flows](flows/README.md)
- [First-time setup](flows/first-time-setup.md)
- [Adding MCP to Claude Desktop](flows/adding-mcp-to-claude-desktop.md)
- [Daily developer workflow](flows/daily-developer-workflow.md)

## Principles and output

- [UX principles](concepts/ux-principles.md): privacy first, fast and minimal, developer experience, composability.
- [Output formats](concepts/output-formats.md): what commands and tools print.

## Open questions

- [Product open questions](questions/product-open-questions.md)
- [All open questions](questions/README.md)
