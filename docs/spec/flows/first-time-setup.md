---
type: flow
updated: 2026-12-24
---

# First-Time Setup

1. Install: `uv tool install --python 3.14 indexed-sh`
2. Verify: `indexed --version`
3. In the repository: `indexed init --write-definition` (on a terminal, `indexed init`
   offers the same). It fetches the model, writes `indexed.toml` and builds it.
4. Connect an agent (`indexed install claude-code`) or run `indexed index search "query"`

In a clone that already commits `indexed.toml`, `indexed init` alone builds every declared
source ([project-init](../features/project-init/product.md)). Outside a Git repository,
`indexed init` only prepares the model; create collections with `indexed index create`.

**Critical:** This must work in <5 minutes.
