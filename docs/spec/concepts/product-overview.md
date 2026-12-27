---
type: concept
updated: 2026-12-27
---

# Product overview

Indexed answers questions whose evidence is spread over code, documentation and tickets,
often in more than one repository. Searching code alone is not the point. Indexing and ranking run
locally by default. Connectors fetch configured sources, and model preparation downloads the
files needed for local inference.

A developer can ask why code exists, find the issue or wiki page that explains
it, and follow the result to the relevant symbol or change. Developers and
agents in the same project search the same repository-selected collections.
Multiple projects can use the same index data.

**Shipped today:** local files, Jira, Confluence, Outline, GitHub (issues, pull
requests, Projects) and Notion through CLI and MCP, one ranked result list across them, Git
provenance and opt-in Git history search, local watching, editor navigation and installers for nine agent hosts.

**On `main`, unreleased:** Slack, server refresh of remote sources, recorded links between
tickets, pull requests, commits and files ([knowledge graph](knowledge-graph.md)), and opt-in
remote embeddings and vector stores.

**Readiness target:** shared global collections with a repo definition, measured
merged search over GitHub issues, a local Markdown wiki and code, searchable Git
history and development sources, code graph traversal, a full language server for
supported languages, and plugin setup across the target agent clients. Clear
documentation and product copy make these workflows usable from a clean install.

**Status:** [Alpha v0.4.0](https://github.com/LennardZuendorf/indexed/releases/tag/v0.4.0).

**Privacy:** keep indexing, embedding and ranking local by default; remote backends are
opt-in. Fetch configured remote sources and requested model files.

- [Readiness milestones](readiness/README.md): the six capabilities the product is measured against.
- [Technical contracts](../tech/readiness-contracts.md): the contracts that constrain their designs.
