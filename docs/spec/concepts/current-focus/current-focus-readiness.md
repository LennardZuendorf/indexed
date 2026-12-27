---
type: concept
updated: 2026-12-27
---

# Current Focus: Readiness

[Current focus](README.md) · [Readiness milestones](../readiness/README.md)

Shared Project Workspace and Merged Project Search closed on 2026-12-03. v0.3.2 shipped
on 2026-12-09 and v0.4.0 on 2026-12-27. The focus is now everyday use: one question answered from code, docs and
tickets together, across repositories.

Order:

1. **[One Engine](https://github.com/LennardZuendorf/indexed/milestone/18), first half.** Done: v2 is the only engine
   ([#466](https://github.com/LennardZuendorf/indexed/pull/466)).
2. **[Project Setup](https://github.com/LennardZuendorf/indexed/milestone/17).** Done: declare sources once and build them with `indexed init`
   ([project-init](../../features/project-init/product.md), [#476](https://github.com/LennardZuendorf/indexed/issues/476)).
3. **[One Engine](https://github.com/LennardZuendorf/indexed/milestone/18), second half.** Done: [#477](https://github.com/LennardZuendorf/indexed/issues/477)
   closed on 2026-12-26.
4. **[Fresh and Connected Sources](https://github.com/LennardZuendorf/indexed/milestone/19), first half.** Remote sources refresh while the server runs ([#481](https://github.com/LennardZuendorf/indexed/issues/481)): on `main`, unreleased; live-tenant checks open.
5. **[Linked Evidence](https://github.com/LennardZuendorf/indexed/milestone/20).** Ticket, PR, commit and file
   ([knowledge graph](../knowledge-graph.md), [#148](https://github.com/LennardZuendorf/indexed/issues/148), [#355](https://github.com/LennardZuendorf/indexed/issues/355)). Stages 0 and 1 are on `main`, unreleased; their measurement is pending.
6. **[Fresh and Connected Sources](https://github.com/LennardZuendorf/indexed/milestone/19), second half.** Notion shipped in v0.4.0 and awaits a live-workspace check ([#91](https://github.com/LennardZuendorf/indexed/issues/91)). Slack ([#479](https://github.com/LennardZuendorf/indexed/issues/479)) is on `main`, unreleased, and awaits the same check.

Still open from before: installer verification for Droid, Hermes Agent and OpenClaw ([#351](https://github.com/LennardZuendorf/indexed/issues/351),
[#352](https://github.com/LennardZuendorf/indexed/issues/352), [#354](https://github.com/LennardZuendorf/indexed/issues/354)), and the macOS MCP catch-up timeout ([#358](https://github.com/LennardZuendorf/indexed/issues/358)), which
has its import-race fix on `main` and needs a macOS run.
