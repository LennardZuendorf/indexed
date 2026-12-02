---
type: concept
updated: 2026-12-02
---

# Merged Project Search (M2)

[GitHub milestone 12](https://github.com/LennardZuendorf/indexed/milestone/12) · [Parent issue #340](https://github.com/LennardZuendorf/indexed/issues/340) · [Readiness](README.md)

A developer can ask one question across GitHub issues, a local Markdown wiki and code. Results explain where the evidence came from and remain useful for both exact identifiers and broader questions.

| Requirement | Observable behavior |
| --- | --- |
| Unified ranking | One scoped result list can combine relevant records from all three source types. Query and result controls have equivalent meaning through CLI and MCP. Equivalent duplicates do not crowd out relevant hits, and the result preserves independently attributable source references. |
| Verifiable results | Each hit identifies its source and provides the best supported location for citation. A selected hit can expand to bounded nearby evidence while preserving the distinction between the match and added context. |
| Honest outcomes | A healthy zero-match search, partial source failure and total failure produce distinguishable outcomes. GitHub discussion omissions caused by connector limits are visible. A stale expansion reference reports staleness or a missing target. |
| Measured ranking | Compare dense, dense with reranking, hybrid and hybrid with reranking against the strongest existing baseline. Choose the default using the agreed results and document its tradeoffs. |

**Acceptance.** Recover the issue, policy page and implementation in the shared workflow, and prove CLI/MCP parity for search and expansion. Test a failed source alongside healthy sources and a query with no matching evidence. Freeze held-out judgments and quality/latency gates before comparison. Publish per-source and combined ranking quality, exact-identifier and semantic results, distractors on unanswerable queries, latency and the winning configuration.

Ranking budgets, fusion policy and the public expansion surface belong to the feature design.

**Baseline.** [M2 mixed-source baseline](../../eval/m2-baseline.md) measures dense and
dense+rerank on a held-out 27-case golden set over the three source types. Dense+rerank
is the strongest current baseline (pooled hit@5 0.955, MRR 0.955); #205 has to beat it
without inheriting its one unanswerable leak.

**Decision (#205).** [M2 four-variant ranking benchmark](../../eval/m2-ranking.md)
measures dense, dense+rerank, hybrid and hybrid+rerank on the same frozen set.
`hybrid` is the default: it matches the strongest baseline's MRR (0.955, 21/22) at
159 ms p50 instead of 2259 ms, with no unanswerable leak, and keeps every source
inside the 0.60 top-10 share ceiling. `[core.v2.ranking] mode` is the one switch
that restores the cosine order; reranking stays opt-in and buys nothing here.

**Decision (#397 — zero-match).** The benchmark's abstention floor (`0.60`
unified relevance, frozen in `eval/m2/cases.json` before any variant ran) was
applied by the harness *after* the payload was built; the product applied no
floor at all, so at the shipped defaults an unanswerable query returned the
nearest `max_docs` documents as if they answered. The acceptance run at
`cd81243d` over a three-source scope found exactly that (best relevance 0.18 for
the negative probe against 0.635–0.812 for the answered one). A floor was then
applied where both engines converge — in unified relevance, before the payload —
and the payload states it: `abstained: true` means candidates existed and none
cleared the floor, which is distinct from "nothing matched" and from a `failed`
source. Initially that floor *was* the frozen `0.60`, which made the published
ranking table describe the configuration users ran.

**Updated 2026-12-02 — the product floor is now `0.45`, measured on a real
corpus.** The pin to the harness constant stopped being honest the moment the
product was used on real material: on the dogfood scope (1 071 documents) `0.60`
abstained on **ten of ten** answerable queries, whose answers sat at
0.4714–0.5931, while still admitting the one unanswerable query that scored
0.6432. `0.45` is the midpoint of the measured gap and keeps all ten; the M2
harness keeps its own frozen `0.60` and applies it explicitly, so the published
MRR stays comparable with itself. The payload now also carries what the floor
removed (`suppressed_hits`, `suppressed_documents`, `top_suppressed_relevance`),
because `abstained: true` alone could not tell a refusal that hid nothing from
one that hid an answer. Report:
[abstention floor on a real corpus](../../eval/abstention-floor-2026-12-02.md).

Measured with the floor off over the 27-case golden set (hybrid, engine 2, after
both engines stopped embedding the source path), the band is **not separable**:
answerable best relevance runs 0.5121–1.0828, unanswerable 0.2472–0.5938, so
0.60 is the lowest zero-leak value and it abstains on one answerable case
(`code-fail-on-empty`, 0.5121) — the 21/22 = 0.9545 MRR the report publishes.
That overlap is the honest reading of the policy: it trades one weak answer for
no false answers. The floor is re-measured in the same cycle as the embedder fix
that removed the old path dilution (#397 follow-up for v1, #403 for v2), which
keeps it a policy rather than a number fitted to one engine's path prefix.

Design in [project-search/tech.md](../../features/project-search/tech.md);
`docs/reference/search-output.md` documents the abstained payload.

Issues: [#204 evaluation](https://github.com/LennardZuendorf/indexed/issues/204) · [#205 hybrid search](https://github.com/LennardZuendorf/indexed/issues/205) · [#219 expansion](https://github.com/LennardZuendorf/indexed/issues/219) · [#108 inspect](https://github.com/LennardZuendorf/indexed/issues/108) · [#109 search output](https://github.com/LennardZuendorf/indexed/issues/109) · [#125 error integrity](https://github.com/LennardZuendorf/indexed/issues/125) · [#356 discussion coverage](https://github.com/LennardZuendorf/indexed/issues/356).
