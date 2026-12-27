---
type: area
updated: 2026-12-27
code: [src/indexed/core, src/indexed/connectors]
---

# Indexing

| Feature | Status | Description |
|---------|--------|-------------|
| **File System** | ✅ Shipped | Index local files (.pdf, .docx, .pptx, .md, etc.) |
| **Jira Cloud** | ✅ Shipped | Index Jira Cloud issues with JQL filtering |
| **Jira Server/DC** | ✅ Shipped | Index on-premises Jira with JQL filtering |
| **Confluence Cloud** | ✅ Shipped | Index Confluence Cloud pages with CQL filtering |
| **Confluence Server/DC** | ✅ Shipped | Index on-premises Confluence with CQL filtering |
| **Outline Wiki** | ✅ Shipped | Index Outline docs + attachments (Cloud or self-hosted) |
| **Chunking** | ✅ Shipped | Split documents into searchable chunks (configurable size/overlap) |
| **Incremental Updates** | ✅ Shipped | Update collections without full re-index; on `main`, unreleased: remote sources fetch only changes and remove confirmed deletions (Slack re-reads in full) |
| **Local watching** | ✅ Shipped | `indexed index watch` keeps a local collection current; MCP watching is opt-in (`[mcp] watch_enabled`) for the local collections present at startup |
| **Batch Processing** | ✅ Shipped | Efficient batch embedding generation |
| **GitHub Issues/PRs/Projects** | ◑ Mostly shipped | Index issues, PR threads, and Projects v2 boards ([Feature Sequence](../concepts/feature-sequence.md) Feature 19 — chunk-hash reuse follow-up not yet planned) |
| **Git history** | ✅ Shipped | Search commit messages and diffs of a checkout, opt-in (`developer.history`) |
| Google Drive | 📋 Planned | Index Google Docs, Sheets, Slides |
| **Notion** | ✅ Shipped | Index shared Notion pages and databases, with removals on update; awaiting a live-workspace check ([notion-connector](../features/notion-connector/product.md)) |
| Declared sources | ✅ Shipped | `indexed init` builds the sources declared in `indexed.toml`, local and remote ([project-init](../features/project-init/product.md)) |
| **Slack** | ✅ Built, unreleased | Index threads and messages of listed channels, with removals on update; awaiting a live-workspace check ([connectors-slack](../tech/connectors/connectors-slack.md)) |
| **Remote refresh** | ✅ Built, unreleased | Opt-in refresh while MCP runs, not for Slack ([background-refresh](../features/background-refresh/product.md)) |
| **Opt-in backends** | ✅ Built, unreleased | Remote embedding providers and vector stores; local stays the default ([core-backends](../tech/core/core-backends.md)) |
