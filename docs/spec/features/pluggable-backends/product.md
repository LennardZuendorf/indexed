---
type: feature-product
feature: pluggable-backends
sibling: tech.md
parent: ../../product.md
updated: 2026-12-24
---

# Feature: Pluggable backends — Product

> **Unapproved work in progress.** The plan gate has not been confirmed.

Lets a user opt into a remote embedding provider or another vector store
([#66](https://github.com/LennardZuendorf/indexed/issues/66),
[#7](https://github.com/LennardZuendorf/indexed/issues/7)). The default stays local.

- **R1** The default makes no new network call and adds no startup import.
- **R2** Remote providers and stores are opt-in, and the user sees that content leaves.
- **R3** Keys come from the environment or `~/.indexed/.env`, never TOML and never a repository's files.
- **R4** A collection records its model and store. A mismatch is an error.
- **R5** Provider and store dependencies are optional extras.

**Parent:** [../../product.md](../../product.md) · **Tech:** [tech.md](tech.md) · **Plan:** [plan.md](plan.md)
