---
type: report
updated: 2026-12-02
---

# M2 mixed-source baseline

Measured 2026-12-02 on the held-out M2 golden set: 27 cases over one project
scope with three source types — 8 recorded GitHub issue fixtures, 8 Markdown
wiki pages and 8 source files. Twenty-two cases are answerable, five are
deliberately unanswerable, and nine are keyed on exact identifiers.

**The strongest current baseline is dense + rerank: pooled hit@5 0.955 and MRR
0.955 (dense: 0.909 / 0.909), at 3.53 s p50 / 3.99 s p95 and one unanswerable
leak — that is the number #205 has to beat.**

## Measurement identity

| Item | Value |
|---|---|
| Corpus | `eval/m2/corpus` — 24 files, three source types |
| Corpus tree SHA-256 | `f9c4ef5c61c27abe540cdf1c88fada6ce284be755804650da0486d1352db4a1b` |
| Case set | `eval/m2/cases.json` — 27 cases, SHA-256 `52d66001855d10bba22348caa484395fb8cf0335983dfa9a0d3b487f88f79f88` |
| Engine | 2 (v2), `sentence-transformers/all-MiniLM-L6-v2`, each chunk embedded from its content only (no leading source path, #403) |
| Reranker | `cross-encoder/ms-marco-MiniLM-L-6-v2` (rerank variant only) |
| Retrieval | `max_docs` 10, document-level ranking, `k` = 5 |
| Abstention floor | 0.60 unified relevance, frozen before the variant comparison |
| Machine | arm64, Linux 6.12, Python 3.13.5, 4 CPU |
| Raw report | [`report.json`](../../../eval/m2/report.json) — per-case rankings and latencies |

Every case is scored against its own source's slice of the scoped result list,
so attribution cannot borrow another source's hit. The full three-source list
is still what the payload returns; the slice only decides which documents count
for that case. A document whose best unified relevance is below 0.60 is not
reported as an answer: if the source returned candidates but none clear the
floor, the case is recorded as abstained rather than answered by a near-miss.

## Results per variant and source

| Variant | Source | Cases (answerable) | hit@5 | MRR | p50 ms | p95 ms | Unanswerable leaks |
|---|---|---:|---:|---:|---:|---:|---:|
| dense | issues | 8 (8) | 1.000 | 1.000 | 237 | 342 | 0 |
| dense | wiki | 10 (7) | 1.000 | 1.000 | 231 | 372 | 0 |
| dense | code | 9 (7) | 0.714 | 0.714 | 233 | 261 | 0 |
| dense+rerank | issues | 8 (8) | 1.000 | 1.000 | 3491 | 3686 | 0 |
| dense+rerank | wiki | 10 (7) | 1.000 | 1.000 | 3459 | 3889 | 1 |
| dense+rerank | code | 9 (7) | 0.857 | 0.857 | 3553 | 4247 | 0 |

Pooled over all 22 answerable cases:

| Variant | hit@5 | MRR | p50 ms | p95 ms | Leaks |
|---|---:|---:|---:|---:|---:|
| dense | 0.909 | 0.909 | 233 | 342 | 0 |
| dense+rerank | 0.955 | 0.955 | 3529 | 3990 | 1 |

Exact-identifier slice (nine cases, all answerable): dense 0.889 hit@5 /
0.889 MRR; dense+rerank 0.889 / 0.889.

## What the numbers say

- **Source attribution is uneven.** Issues and wiki answer every case in both
  variants. Code is the weak source: dense abstains on two of seven answers
  (`code-fail-on-empty` at 0.493, `code-hit-rate` at 0.510 — both below the 0.60
  floor). Rerank recovers `code-fail-on-empty` and still abstains on
  `code-hit-rate`.
- **Rerank buys recall at roughly 15x latency.** It lifts pooled hit@5 by 0.05
  and recovers the fail-on-empty answer, but p50 rises from 233 ms to 3.53 s
  because this harness resolves the cross-encoder per query.
- **Rerank also promotes a distractor.** The unanswerable Postgres question
  returns the local-first ADR — a document that *denies* using Postgres — as a
  top hit. Dense abstains it. A hybrid ranker (#205) has to gain the rerank
  recall without inheriting this leak.
- **The floor is a policy, not a result.** It suppresses two borderline code
  answers in dense. Both the suppression and the one rerank leak are visible
  here on purpose; hiding either would make the baseline look cleaner than the
  system is.
- **The engine measures what users run.** Both engines have embedded chunk
  *content* only since #403 (v1 at its embed call, v2 by presetting each node's
  embedding), so this table no longer carries the directory-depth dilution that
  held dense at 0.864 / code 0.571: the same three-source corpus now scores
  0.909 / code 0.714, and `code-default-batch-size` (0.632) clears the floor in
  the dense order. The abstention floor and its band are re-justified against
  these vectors in [project-search/tech.md](../features/project-search/tech.md).

## Reproduce

Provision the two models once, then measure offline:

```bash
uv run python -c 'from huggingface_hub import snapshot_download; snapshot_download("sentence-transformers/all-MiniLM-L6-v2"); snapshot_download("cross-encoder/ms-marco-MiniLM-L-6-v2")'
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run python scripts/measure_m2_baseline.py --out eval/m2/report.json
uv run pytest tests/eval tests/unit/indexed/eval/test_mixed.py -q
```

The corpus is committed and hash-checked; the script never calls the GitHub
API. `tests/eval/test_mixed_corpus.py` pins the three contract claims: every
case resolves to a scoped list with `document_label`, path/url and
`label_source`; every unanswerable case abstains; and the report writer emits
one row per (variant × source) or refuses the matrix.

## Limits

Twenty-seven cases on one small authored project do not establish general
retrieval quality. The issue fixtures are sanitized recordings in the GitHub
REST shape of a fictional `acme/orbit` project, not live API responses. Latency
is per-query harness cost (model resolution included), not warm server latency.
This report's script measures the two pre-#205 variants; the four-variant
comparison that chose `hybrid` — including its row on this same set, measured
the same day on the same vectors — is
[M2 four-variant cross-source ranking benchmark](m2-ranking.md).
