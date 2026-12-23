---
type: flow
updated: 2026-12-23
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

A `version = 2` file can also declare how that collection is built; step 4 is still needed.

[Project init](../features/project-init/product.md) is meant to fold step 4 and the file
above into `indexed init`.

**Critical:** This must work in <5 minutes.
