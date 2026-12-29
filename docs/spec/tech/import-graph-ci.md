---
type: tech
updated: 2026-12-27
applies: [scripts/check_imports.py, "src/indexed/**"]
---

# Import-Graph CI

`scripts/check_imports.py` (part of `task lint`)
AST-walks `src/indexed` and fails on forbidden edges — the four rules above,
expanded:

| From | Must NOT import |
|------|-----------------|
| `core` | `connectors`, `cli`, `mcp` |
| `connectors` | `core`, `cli`, `mcp` |
| `config`, `parsing`, `utils`, `protocols` | `core`, `connectors`, `cli`, `mcp` |

`lsp` counts with `cli`/`mcp` in the table. These sit at the top of the stack and may
import any subpackage, except `core.v1`/`core.v2` directly ([facade rule](core-facade-wiring.md)). Run `python scripts/check_imports.py --self-test`
to verify a synthetic forbidden edge is still caught.
