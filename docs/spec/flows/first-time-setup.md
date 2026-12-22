---
type: flow
updated: 2026-12-22
---

# First-Time Setup

1. Install: `uv tool install indexed-sh`
2. Verify: `indexed --version`
3. Prepare the default model: `indexed init`
4. Create first collection: `indexed index create files --collection docs --path ./docs`
5. Search: `indexed index search "query"`

For MCP, also commit an `indexed.toml` at the repository root that names the collection. Every
MCP search fails without it, and no command writes it today:

```toml
version = 1

[collections]
use = ["docs"]
```

[Source sync](../features/source-sync/product.md) is meant to replace step 4 and the file
above with one command.

**Critical:** This must work in <5 minutes.
