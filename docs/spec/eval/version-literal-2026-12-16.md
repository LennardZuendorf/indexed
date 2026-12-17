---
type: report
updated: 2026-12-17
---

# A version is an identity token, not two dotted numbers

**Date:** 2026-12-16 · **Status:** measured · **Issue:** [indexed#463](https://github.com/LennardZuendorf/indexed/issues/463)
**Harness:** `scripts/measure_version_queries.py` over `eval/versions/` (8 release-notes pages, 24 cases)

## The defect

A query that names a version could not find that version's release notes. On a
product with a release history, the version is the single most discriminating
term a user can type — and it was the one term the ranking ignored:

```
query: "indexed v0.3.2 release notes"
  1  indexed-v0.4.0-release-notes.md
  2  indexed-v0.3.1-release-notes.md
  3  indexed-v0.3.1-release-notes.md
  4  indexed-v0.3.0-release-notes.md      ← v0.3.2 not in the top 4 at all
```

Release notes are near-duplicates by construction: same headings, same
vocabulary, differing mainly in the version and a few sentences. Dense vectors
therefore put the whole family in a tight cluster, and the only discriminator
carries **no semantics at all** — a version names an identity. A signal that is
purely semantic cannot separate eight documents that differ only by identity.

## Two causes, measured separately

1. **Tokenisation dropped the token.** `tokenize()` matched `[a-z0-9]+`, so
   `v0.3.2` became `v0 3 2` — three tokens that every page in the family
   contains. The identifying term did not exist in the index.
2. **The lift was too small to matter.** Even present, one term in a short query
   cannot overcome a ~0.10 cosine gap between near-identical pages through
   `LEXICAL_TIE_BREAK = 0.02`.

Both had to be fixed; either alone is insufficient. Fusion formulas were tested
offline against recorded signals before choosing one: chunk presence 0.833,
doc-level BM25 share 0.792, class-then-BM25 order 0.500, **document count share
0.917** — the rule that shipped.

## The fix

- **`tokenize()` emits each dotted-numeric run as one extra compound token
  alongside the split ones**, on both the query and the document side. `v0.3.2`
  now yields `[..., "v0", "3", "2", "0.3.2"]`. The split tokens are kept, so
  nothing that matched before stops matching. A date (`2026-12-16`) has no dots
  and produces no compound token.
- **`literal_terms()`** returns the query's dotted-numeric literals.
  **`_literal_share()`** counts, per *document*, how many of its chunks carry
  the literal **as a whole dotted run** — the same `tokenize` the query goes
  through, so `v0.3.20` does not vouch for a `0.3.2` query — and divides by the
  maximum such count over the scope: the best-evidenced document earns the full
  lift and its rivals earn their ratio. A literal the scope does not contain
  makes `top == 0` and the signal entirely inert.
- The lift is **a share of the existing, bounded `IDENTIFIER_BONUS`**, never a
  second bonus: a hit that quotes an identifier *and* names a literal takes the
  stronger of the two once, not both. Evidence therefore cannot exceed the
  constant whose floor margin was measured (0.15 against a 0.60 harness floor).
  Several literals contribute their best share, not their sum.
- **Document-scoped, not chunk-scoped:** every chunk of a document gets the same
  lift, so a document still ranks by its best chunk and the displayed relevance
  stays monotone with the shown order (#451).

Dense stays pure cosine; the change is in the hybrid path only, and
`indexed.search/1`'s payload shape is unchanged.

## Before and after

Same 24 cases, same 8-document corpus, same collection build
(`engine="2"`). Baseline is `main` at `4324263f`; candidate is `0c8335a1`.
Document-level metrics.

| arm | hit@1 before | hit@1 after | MRR before | MRR after |
|---|---:|---:|---:|---:|
| dense | 0.625 | 0.625 | 0.772 | 0.772 |
| BM25 | 0.667 | 0.917 | 0.784 | 0.958 |
| **hybrid (shipped default)** | **0.625** | **1.000** | **0.779** | **1.000** |

Dense is unmoved by construction — the tokenizer is not in the dense path, and
leaving it unmoved is the point: the improvement is attributable to evidence,
not to a shifted semantic scale.

### Which cases moved

Nine of 24 moved, all upward, on the hybrid arm. **No case regressed on any
arm.**

| case | before | after |
|---|---:|---:|
| `v0.0.11-weak-paraphrase` | 2 | 1 |
| `v0.1.0-named-first` | 2 | 1 |
| `v0.1.0-named-second` | 2 | 1 |
| `v0.1.0-weak-paraphrase` | 5 | 1 |
| `v0.1.1-weak-paraphrase` | 3 | 1 |
| `v0.3.0-named-second` | 3 | 1 |
| `v0.3.0-weak-paraphrase` | 2 | 1 |
| `v0.3.1-weak-paraphrase` | 3 | 1 |
| `v0.3.2-weak-paraphrase` | 2 | 1 |

15/24 → 24/24 at rank 1.

## On the real 10k-chunk corpus

The 8-document set is a regression fixture, not a difficulty bar: it is small
enough that a fix could plausibly be fitted to it. The same 24 cases were also
measured on a **v2 copy of the live `wiki` collection (203 documents, 10,808
chunks, MiniLM)** — where the defect was originally observed:

| configuration | hit@1 | hit@5 | MRR |
|---|---:|---:|---:|
| dense only | 0.375 | 0.917 | 0.583 |
| shipped hybrid | 0.417 | 0.917 | 0.619 |
| hybrid + dotted tokenizer | 0.458 | 0.958 | 0.659 |
| **hybrid + dotted tokenizer + literal evidence** | **0.917** | **1.000** | **0.948** |

Both causes are visible in the split: the tokenizer alone moves the needle a
little, the bounded evidence rule moves it the rest of the way.

## Why this does not reach every user yet

The live `wiki` / `code` collections are **v1** collections, and v1 has no
lexical arm at all — it answers in pure FAISS/cosine order. Every measurement
above is on a v2 collection, because that is the only engine that runs this code.
`index create` still defaults to v1.

**Consequence:** this fix improves the engine under development, not the default
path. That is not a defect in this change; it is the case for retiring v1, which
is tracked separately on the product ledger. Recording it here so nobody
re-measures this fix against a v1 collection, finds it inert, and concludes the
diagnosis was wrong — which is exactly what happened once already during this
work.

## Regression check: the M2 frozen baseline

The change adds a signal to the shared fusion path, so it was checked against the
frozen M2 matrix (`scripts/measure_m2_ranking.py`, 27 cases, four variants) at the
same pinned base. **Every number is identical, including all 108 per-case ranks:**

| variant | hit@k before → after | MRR before → after | leaks |
|---|---|---|---|
| dense | 0.9545 → 0.9545 | 0.9091 → 0.9091 | 0 → 0 |
| dense+rerank | 0.9545 → 0.9545 | 0.9545 → 0.9545 | 1 → 1 |
| hybrid | 0.9545 → 0.9545 | 0.9545 → 0.9545 | 0 → 0 |
| hybrid+rerank | 0.9545 → 0.9545 | 0.9545 → 0.9545 | 1 → 1 |

This is inert **by construction**, not by luck: no M2 query contains a dotted
numeric, so `literal_terms()` returns nothing and `literal_share` is empty for
every case. The check exists to prove the new pass cannot disturb ranking it has
no evidence for.

## What it costs

One extra pass over the scope's chunk texts per literal named, and only when the
query contains a dotted numeric. No extra embedding, no reranker, no payload
change.

## Reproducing

```
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
  uv run python scripts/measure_version_queries.py --out /tmp/versions.json
```

The report is written as `indexed.eval.version-report.v1` and carries every
case's rank, so a regression in any single phrasing is visible rather than
averaged away.
