---
type: area
updated: 2026-12-27
code: [src/indexed/mcp]
---

# MCP Integration

| Feature | Status | Description |
|---------|--------|-------------|
| **Tools** | ✅ Shipped | `search`, `search_collection`, `expand`, `navigate`, `search_history` and `open_history` |
| **Resources** | ✅ Shipped | Collection listings and status endpoints |
| **Stdio Transport** | ✅ Shipped | For Claude Desktop, Cline |
| **HTTP Transport** | ✅ Shipped | Network-accessible server |
| **SSE Transport** | ✅ Shipped | Server-Sent Events streaming |
| **Error Handling** | ✅ Shipped | Rich error messages with context |
| **Request scope** | ✅ Shipped | Every request resolves its repository's `indexed.toml` ([mcp-request-scope](../features/mcp-request-scope/product.md)) |
| Remote refresh | 📋 Planned | Keep remote sources current while the server runs ([#481](https://github.com/LennardZuendorf/indexed/issues/481)) |
| Streaming Results | 📋 Planned | Progressive result delivery |
| Subscriptions | 📋 Planned | Real-time collection updates |
