---
type: feature-tech
feature: init-setup
sibling: product.md
parent: ../../tech.md
updated: 2026-12-27
---

# Feature: Init Setup and Global Default — Architecture

**Product:** [product.md](product.md) · **Plan:** [plan.md](plan.md)

- **Fallback, not a synthetic file.** The MCP request scope holds an optional definition and
  its own workspace directory. Without a definition every consumer passes "no selection",
  which the engine already reads as the whole store.
- **Failure is not absence.** Parse errors, ambiguous roots, a path that is not a directory
  and an unanswered `roots/list` from a client that advertises it stay errors.
- **One writer.** `init` and the offer after `create` share one setup flow. It only creates,
  exclusively, and parses the text before writing it. Building stays `build_sources`, so
  credentials and host trust work as they do for a hand-written file.
- **One prompt gate.** `prompts.can_prompt()`.
