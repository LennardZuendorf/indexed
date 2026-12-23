---
type: concept
updated: 2026-12-23
---

# Current Focus: Readiness

[Current focus](README.md) · [Readiness milestones](../readiness/README.md)

Shared Project Workspace and Merged Project Search closed on 2026-12-03, and v0.3.2 shipped
on 2026-12-09. The focus is now everyday use: one question answered from code, docs and
tickets together, across repositories.

Order:

1. **Setup.** Declare sources once and build them with `indexed init`
   ([project-init](../../features/project-init/product.md), [#476](https://github.com/LennardZuendorf/indexed/issues/476)).
2. **One engine.** Make v2 the default and only engine
   ([#466](https://github.com/LennardZuendorf/indexed/pull/466)). #482 made it fast and better
   at exact names, but new collections still start on v1. Remaining names: [#477](https://github.com/LennardZuendorf/indexed/issues/477).
3. **Freshness.** Remote sources refresh while the server runs ([#481](https://github.com/LennardZuendorf/indexed/issues/481)).
4. **Linked evidence.** Ticket, PR, commit and file
   ([knowledge graph](../knowledge-graph.md), [#148](https://github.com/LennardZuendorf/indexed/issues/148), [#355](https://github.com/LennardZuendorf/indexed/issues/355)).
5. **More sources.** Notion ([#91](https://github.com/LennardZuendorf/indexed/issues/91)), then Slack ([#479](https://github.com/LennardZuendorf/indexed/issues/479)).

Still open from before: installers for Droid, Hermes Agent and OpenClaw ([#351](https://github.com/LennardZuendorf/indexed/issues/351),
[#352](https://github.com/LennardZuendorf/indexed/issues/352), [#354](https://github.com/LennardZuendorf/indexed/issues/354)), and the macOS MCP catch-up timeout ([#358](https://github.com/LennardZuendorf/indexed/issues/358)), which
has its import-race fix on `main` and needs a macOS run.
