---
type: flow
updated: 2026-12-24
---

# First-Time Setup

1. Install: `uv tool install --python 3.14 indexed-sh`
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

With a `version = 2` file that declares a `files` source, `indexed init` builds it, so
step 4 is not needed: clone, `indexed init`, search.

[Project init](../features/project-init/product.md) is still to build the remote source
types and to offer to write the first file.

**Critical:** This must work in <5 minutes.
