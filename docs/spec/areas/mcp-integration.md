---
type: area
updated: 2026-12-24
code: [src/indexed/mcp]
---

# MCP Integration

| Feature | Status | Description |
|---------|--------|-------------|
| **Tools** | ✅ Shipped | `search` and `search_collection` |
| **Trail** | ✅ Built, unreleased | `trail(collection, target, workspace?)` returns `indexed.trail/1`, scoped as `expand`; equal to `index trail --json` ([knowledge-graph](../features/knowledge-graph/design.md)) |
| **Links** | ✅ Built, unreleased | `links(node, depth?, relations?, workspace?)` returns `indexed.links/1`, scoped as `trail` |
| **Resources** | ✅ Shipped | Collection listings and status endpoints |
| **Stdio Transport** | ✅ Shipped | For Claude Desktop, Cline |
| **HTTP Transport** | ✅ Shipped | Network-accessible server |
| **SSE Transport** | ✅ Shipped | Server-Sent Events streaming |
| **Error Handling** | ✅ Shipped | Rich error messages with context |
| **Request scope** | ✅ Shipped | Every request resolves its repository's `indexed.toml` ([mcp-request-scope](../features/mcp-request-scope/product.md)) |
| **Remote refresh** | ✅ Shipped | Opt-in (`[mcp] refresh_enabled`): keeps remote sources current while the server runs; off on Windows, not yet checked against live tenants ([background-refresh](../features/background-refresh/product.md)) |
| Streaming Results | 📋 Planned | Progressive result delivery |
| Subscriptions | 📋 Planned | Real-time collection updates |
