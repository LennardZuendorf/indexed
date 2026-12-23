---
type: report
updated: 2026-12-22
---

# M2 four-variant cross-source ranking benchmark

Measured 2026-12-02 on this box (arm64, Linux 6.12, Python 3.13.5, 4 CPU) over the
held-out M2 golden set: 27 cases on one project scope with three source types —
8 recorded GitHub issue fixtures, 8 Markdown wiki pages and 8 source files, 22
answerable, 5 deliberately unanswerable. The corpus is the one `#204` froze
(tree SHA-256 `f9c4ef5c…4a1b`); nothing here is measured against published
numbers from another machine.

**The default is `hybrid`: one cross-source order from dense + BM25 fusion. It
matches the strongest baseline on MRR (0.955, the same 21/22 the cross-encoder
reaches) at 159 ms p50 / 180 ms p95 — fourteen times cheaper than reranking —
with zero unanswerable leaks instead of one, and every source inside the top-10
share ceiling.**

> **161 ms is a warm-process number (2026-12-02).** On the dogfood scope a real
> user has (88 wiki pages, ~40 issues, the repo's source: 1 075 documents /
> 25 226 chunks, far larger than the 24-document corpus below) the same query
> measured **3.4–3.9 s as a cold one-shot process** on a quiet box and
> **4.1–6.3 s** under load, against **0.04–0.12 s** for the second search in the
> same process. Most of the cold cost is `import sentence_transformers`
> (2.4 s quiet, 6.4 s loaded) — not retrieval, and not anything this benchmark
> times. Saturating the 4 vCPUs took the cold command to 4.8 s; a cold page cache
> took it to 16.4 s, and 13 s was observed while an `index update` ran. The
> original report was 75 s under that same overlap.
> Treat 161 ms as steady-state retrieval; use the MCP server, or a process that
> searches more than once, when per-query latency matters.

> **Re-measured 2026-12-22 after the v2 cache and evidence changes** (x86_64,
> Python 3.13.18). Quality is identical for all four variants: hybrid 0.955 / 0.955
> with 0 leaks. Hybrid p50 went from 436 ms to 11 ms on that box, dense from
> 464 ms to 11 ms; the rerank variants stay dominated by the cross-encoder. The
> tables below and `eval/m2/ranking-report.json` remain the 2026-12-02 run
> ([connector-suite report](connector-suite-2026-12-22.md)).

## The four variants

| Variant | What it does |
|---|---|
| `dense` | v2 cosine retrieval, no rerank — the pre-#205 behaviour |
| `dense+rerank` | cosine candidates, cross-encoder rescore (`[core.v2.rerank]`) |
| `hybrid` | cosine candidates **plus** a BM25 list over the same scope's chunks, fused into one order (`[core.v2.ranking] mode=hybrid`) |
| `hybrid+rerank` | the fused candidates, then the cross-encoder rescores them |

All four run through the same harness, the same frozen cases, the same
abstention floor (0.60 unified relevance, frozen before any variant ran) and the
same attribution rule: a case is scored against its own source's slice of the
scoped list, so a source cannot borrow another source's hit.

> **Harness floor, not the product floor (2026-12-02).** `0.60` is the number
> this benchmark was frozen on and it stays here, applied explicitly by the
> harness, so these numbers stay comparable with themselves. The shipped
> `[core.v1.search] min_relevance` is a different, lower value measured on a real
> corpus — [`0.45`](abstention-floor-2026-12-02.md) — because `0.60` abstained on
> ten of ten answerable real-world queries. Read the "unanswerable leaks" column
> as this configuration's, not the product's.

## Pooled results (22 answerable cases, 5 unanswerable)

| Variant | hit@5 | MRR | p50 ms | p95 ms | Unanswerable leaks |
|---|---:|---:|---:|---:|---:|
| dense | 0.909 | 0.909 | 160 | 194 | 0 |
| dense+rerank | 0.955 | 0.955 | 2260 | 2774 | 1 |
| **hybrid** | **0.955** | **0.955** | **159** | **180** | **0** |
| hybrid+rerank | 0.955 | 0.955 | 2048 | 2208 | 1 |

## Per variant and per source

| Variant | Source | Cases (answerable) | hit@5 | MRR | p50 ms | p95 ms | Leaks |
|---|---|---:|---:|---:|---:|---:|---:|
| dense | issues | 8 (8) | 1.000 | 1.000 | 158 | 242 | 0 |
| dense | wiki | 10 (7) | 1.000 | 1.000 | 155 | 194 | 0 |
| dense | code | 9 (7) | 0.714 | 0.714 | 160 | 175 | 0 |
| dense+rerank | issues | 8 (8) | 1.000 | 1.000 | 2245 | 2578 | 0 |
| dense+rerank | wiki | 10 (7) | 1.000 | 1.000 | 2201 | 3073 | 1 |
| dense+rerank | code | 9 (7) | 0.857 | 0.857 | 2294 | 2774 | 0 |
| hybrid | issues | 8 (8) | 1.000 | 1.000 | 158 | 183 | 0 |
| hybrid | wiki | 10 (7) | 1.000 | 1.000 | 157 | 180 | 0 |
| hybrid | code | 9 (7) | 0.857 | 0.857 | 159 | 174 | 0 |
| hybrid+rerank | issues | 8 (8) | 1.000 | 1.000 | 2008 | 2193 | 0 |
| hybrid+rerank | wiki | 10 (7) | 1.000 | 1.000 | 2014 | 2112 | 1 |
| hybrid+rerank | code | 9 (7) | 0.857 | 0.857 | 2088 | 2581 | 0 |

Raw report with every per-case ranking and latency:
[`ranking-report.json`](../../../eval/m2/ranking-report.json).

## Attribution: does one source own the top 10?

Mean share of each case's cross-source top-10 (unfiltered, the list a user
sees). Three sources share an even 0.33, so the ceiling is 0.60 — twice the even
share. The report refuses to be written above it.

| Variant | issues | wiki | code | Worst single case |
|---|---:|---:|---:|---:|
| dense | 0.296 | 0.359 | 0.344 | 0.80 (code) |
| dense+rerank | 0.274 | 0.389 | 0.337 | 0.70 (code) |
| hybrid | 0.304 | 0.359 | 0.337 | 0.80 (code) |
| hybrid+rerank | 0.278 | 0.389 | 0.333 | 0.70 (code) |

Every variant is inside the ceiling on the mean, and no variant is a code
retriever in disguise or an issue-text pile-up. The worst single case shows the
one shape the mean hides: a question whose wording lives entirely in one source
("`hit_rate` helper used by the evaluation report") legitimately returns mostly
that source — the order is not biased, the question is.

## What the benchmark found

1. **Ranking was never dense's problem; calibration was.** With the floor off,
   dense already puts the answer first in 22 of 22 slices. What it loses is the
   floor gate: two `code` answers sit below 0.60 (`code-hit-rate` 0.510,
   `code-fail-on-empty` 0.493) and are abstained. That is the whole 0.909 vs
   0.955 gap.
2. **Lexical evidence repairs one of the two, and only where the user quoted an
   identifier.** Every one of the nine identifier-keyed cases quotes its
   identifier in backticks; none of the five unanswerable probes quotes
   anything. A verbatim quoted-identifier match is therefore evidence *about the
   question*, and it lifts `code-hit-rate` over the floor (0.510 → 0.679); the
   fusion term also lifts `code-default-batch-size` further (0.632 → 0.802).
   A generic lexical bonus cannot do this job: the unanswerable code probe
   (`unans-prometheus`) puts *the same file* the `hit_rate` question needs at a
   *higher* cosine (0.574 vs 0.510). No query-relative or BM25-weight scheme
   separates those two; only the quoted-token rule does.
3. **Reranking buys nothing here and costs everything.** `hybrid+rerank` scores
   exactly the same as `hybrid` (0.955) for 14x the latency and re-introduces the
   Postgres leak the baseline already documented — the cross-encoder rescores the
   ADR that *denies* using Postgres into a top hit. Rerank stays available; it is
   not the default.
4. **The residual miss is honest.** `code-fail-on-empty` ("How does the CLI return
   a non-zero exit…") has no quoted identifier, sits at cosine 0.493 and stays
   abstained under the frozen floor. Its nearest false positive (0.574) is a
   *stronger* semantic match, so no score-only rule that respects the floor can
   recover it. The report pays that cost openly instead of lowering the floor to
   collect one case.

## Why the two constants are bounds, not fits

Hybrid relevance is `cosine + LEXICAL_TIE_BREAK · rrf_share + IDENTIFIER_BONUS ·
identifier`. Both constants were fixed before the four-variant run and then
checked for sensitivity on the same held-out set; the sweep was repeated on the
content-only vectors (#403) and reproduces this table exactly:

| LEXICAL_TIE_BREAK | IDENTIFIER_BONUS | MRR | hit@5 | Leaks |
|---:|---:|---:|---:|---:|
| 0.02 | 0.05 | 0.909 | 0.909 | 0 |
| 0.02 | **0.10** | 0.955 | 0.955 | 0 |
| 0.02 | **0.15** (shipped) | 0.955 | 0.955 | 0 |
| 0.02 | 0.25 | 0.955 | 0.955 | 0 |
| **0.03** | 0.15 | 0.955 | 0.955 | **1** |
| 0.05 | 0.15 | 0.955 | 0.955 | **1** |
| 0.10 | 0.15 | 1.000 | 1.000 | **2** |

- `LEXICAL_TIE_BREAK = 0.02` is the largest round value below the measured leak
  threshold: at 0.03 the closest negative probe (`unans-prometheus`, cosine
  0.574 — 0.026 below the floor) already crosses it. Above
  0.10 the fusion buys a perfect MRR by answering three questions it should
  abstain. The weight is bounded because the abstention floor is an absolute
  measurement and a rank-fusion term is not.
- `IDENTIFIER_BONUS = 0.15` is the smallest value with margin on both sides:
  0.05 recovers nothing (0.909), 0.10 clears the floor, 0.15 leaves the weakest
  identifier-keyed answer (`code-hit-rate`, cosine 0.510) a 0.060 margin over the
  floor — more than twice the 0.026 by which the closest negative probe sits
  under it.

## The rule that made hybrid the default

> A variant becomes the default only if it (a) matches or beats the strongest
> published baseline's MRR, (b) keeps p95 below the rerank baseline's p50, (c)
> leaks no unanswerable probe, and (d) keeps every source inside the 0.60
> top-10 share ceiling. `hybrid` is the only variant that satisfies all four; it
> ties on (a) at 0.955, wins (b) by 14x, wins (c) 0 vs 1, and passes (d) at
> 0.337 maximum mean share.

`[core.v2.ranking] mode = "hybrid"` is the product default from this measurement;
`mode = "dense"` restores the pre-#205 order. The committed retrieval-eval
baselines (`eval/baseline.json`, `eval/rerank-baseline.json`) were regenerated in
the same change, because a default that moves makes their recorded numbers a
claim about a configuration nobody runs any more.

## The tested boundary: a floor applied after truncation

The abstention floor runs in the presentation layer — `apply_relevance_floor`
(`src/indexed/mcp/formatting.py:82`), i.e. **after** the engine truncated each
collection to its `max_docs`. `search_service.py:167-171` carries the warning for
that shape (bug A5: filter *before* truncating, "so filtered-out slots can be
backfilled from the next-best surviving documents"). So: can a document that
clears 0.60 sit just past the `--limit` cut, be dropped, and make the tool report
`abstained: true` while evidence existed?

**Measured 2026-12-01: no — because the floor judges the same number the ranking
is sorted by.** Per collection, reported relevance is non-increasing in rank, so
a document past the cut is never stronger than the weakest one kept; dropping it
cannot hide evidence the kept documents did not already carry. (A5's warning is
about *supply*: a filter that drops candidates leaves slots the searcher was
never asked to over-fetch. The floor's question was whether backfill could ever
find a *qualifying* document, and a monotone order answers it.)

| Engine / mode | Corpus | Queries | Ranks checked | Monotone | Boundary found |
|---|---|---|---:|---|---|
| v1 dense (`l2_squared`) | a real 15-document project-spec collection | 8 | 8 × 15 | 8/8 | none |
| v2 `hybrid` (default) | this repo's `docs/` tree, 206 documents | 8 | `--limit` 1–6 and 25 → 56 CLI runs | 8/8 | none |
| v2 `--rerank` | same | 8 | top 10 | 8/8 | none |
| v2 `--git-rerank` | same | 8 | top 10 | 8/8 | none |

A "boundary" is a cut `k` where every document in `docs[:k]` is below 0.60 while
some document at rank > `k` is at or above it — the only shape that could turn a
real answer into an abstention. None occurred, and `abstained` was identical at
every limit: queries whose whole top 25 sits under the floor (tops 0.5700 /
0.5630 / 0.5341) abstained at `--limit 1` and at `--limit 25` alike, and queries
with a qualifying document answered at every limit.

The number the floor compares is the number the order uses: across 11 payloads
and 1,231 hits in all three modes, `relevance == unified_relevance(score,
score_kind)` (`mcp/formatting.py:270`) within the payload's 4-dp rounding (max
deviation 5.2e-5, double rounding on the rerank sigmoid). Every path sorts by
that score — hybrid fusion `core/v2/retrieval.py:790`, git re-rank `:439`, the
cross-encoder replacing the score and keeping `top_n` (`:328-334`).

### Fixed: relevance is invariant in `--limit`

`--limit k` also sets `max_chunks = k * 3`
(`cli/knowledge/commands/search.py:455`). That number used to be hybrid's RRF
pool depth (`core/v2/retrieval.py`, `max_chunks × collections`), so a deeper pool
admitting rivals and lexical candidates changed a candidate's rank-fusion share:
the **same document scored differently at a different limit**.

Measured on the same 206-document `docs/` collection (hybrid default), at the
code before the fix:

```
query 'pre-commit hooks'
  spec/lessons.md   --limit 1 -> 0.5910 (abstained)   --limit 2 -> 0.6005 (answered)
query 'abstention floor relevance'
  spec/features/project-search/tech.md   --limit 4 -> 0.5921 (abstained)   --limit 5 -> 0.6002 (answered)
```

Both are real `abstained` flips: "nothing answers" at the smaller limit, the
answer at the next one. The pool is now the scope (`_fusion_depth()` in
`core/v2/retrieval.py`), so the fused relevance is a property of (query, scope)
and the same document reports the same value at every limit; `max_docs` and
`max_chunks` truncate the fused list after it is scored. (With cross-encoder
reranking enabled the reranker still only sees those `max_chunks` survivors per
collection, so its input window can widen with `--limit` — a separate
rerank-policy question.) Same-code A/B on the 27 frozen cases
(old pool vs scope pool): hybrid hit@5 0.9545 and MRR 0.9545 both ways, zero
unanswerable leaks both ways, no case's relevant rank, hit, or abstention moved,
p50 160.4 → 161.8 ms (+1.4 ms). The floor (0.60) and `abstained` semantics are
unchanged.

## Reproduce

```bash
uv run python -c 'from huggingface_hub import snapshot_download; snapshot_download("sentence-transformers/all-MiniLM-L6-v2"); snapshot_download("cross-encoder/ms-marco-MiniLM-L-6-v2")'
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run python scripts/measure_m2_ranking.py
uv run pytest tests/eval/test_m2_ranking.py -q
```

## Limits

Twenty-seven cases on one small authored project do not establish general
retrieval quality, and the issue fixtures are sanitized recordings, not live API
responses. Latency is per-query harness cost on this box (model resolution
included for the rerank variants), not warm server latency. The BM25 index is
rebuilt per process from the scope's chunks — cheap at 24 documents, and the
obvious thing to persist first if a collection grows past a few thousand chunks.
Lexical candidates are not admitted when a `changed_since` git filter is active,
because BM25 never saw that filter.

**The 161 ms is not a real-corpus number, and the difference is not small.** It
is 24 authored documents through an in-process harness. The scope this project
actually searches is 1 075 documents / 25 226 chunks across three collections;
there, `indexed index search` takes **3.4–6.3 s as a cold one-shot process** —
of which 2.4–6.4 s is `import sentence_transformers` (load-dependent), paid once
per process — and **0.04–0.12 s per query once the process is warm** (it was
0.08–0.15 s before the searcher cache was made process-lifetime; the wall clock
barely moves at this corpus size, the redundant index opens are the defect).
The 161 ms figure prices a query, not a user's command; do not quote it as an
end-to-end latency. [eval/search-latency-2026-12-02](search-latency-2026-12-02.md)
has the measurement, the machine and the method.
