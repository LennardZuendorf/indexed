---
type: tech
updated: 2026-12-26
applies: "tests/**"
---

# Testing Strategy

**Target:** >85% coverage on `core`/`connectors`/`config`/`parsing`/`protocols`/
`utils`, measured over unit and integration tests together. `cli`/`mcp` (UI
chrome) are exempt — see [Post-Simplify Structural
Rules](post-simplify-structural-rules.md) and `[tool.coverage.run]`.

```text
tests/
├── unit/          # mirrors src/indexed/'s subpackages; runs in parallel
├── integration/   # CLI → engine → storage with real components; runs serially
│   └── characterization/  # behaviour guards on a real on-disk collection
├── e2e/           # shell smokes against the installed wheel
├── eval/          # retrieval assertions on pinned corpora (eval job)
└── benchmarks/    # performance tests (bench job, weekly)
```

```bash
task check            # what a PR runs for your changes
task check -- --all   # everything
task lint | test | test:unit | e2e | eval
```

Without a global `task`, use `uv run task <name>`. A check stays only if it can
catch a product defect that no other check catches: no tests of the CI itself,
and none that match source text or docs wording.
