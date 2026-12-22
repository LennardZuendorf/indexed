---
type: report
updated: 2026-12-22
---

# Every connector judged over a mocked wire, and what it changed in v2 ranking

**Date:** 2026-12-22 · **Status:** measured
**Harness:** `scripts/measure_connectors.py` over `eval/connectors/` (84 documents, 7 sources, 140 cases)
**Applies to:** engine v2 only; v1 ranking is untouched

## The gap

`eval/cases.json` and `eval/versions/` index files, and `eval/m2/` reads recorded
GitHub issues through its own fixture reader. No retrieval number covered Jira
Server, Jira Cloud, Confluence Server, Confluence Cloud or Outline, and none
passed through a remote connector's reader. A converter that dropped comments or
a page would have left every eval green.

## The suite

Twelve documents per source, from one fictional company, so a question has
plausible rivals in the other systems. The readers, pagination, authentication
headers, parsing and chunking are the product's own; only the HTTP transport is
replaced, and a request nobody mocked raises. Each case is asked twice: against
all seven collections (`scope`, the headline) and against its own source (`solo`).

- 98 answerable cases (paraphrase, keyword, comment-only, identifier, ticket key,
  quoted, title) and 42 with no answer (off-topic, near-miss, absent identifier).
- `answered` = the right document is in the top 5 **and** clears the product's
  0.45 floor. `leaked` = nothing answers the question and a hit clears it anyway.
- Cases are split `dev` (50+22) and `holdout` (48+20). Weights and thresholds
  were chosen on `dev`, M2, the version suite and `eval/cases.json`.

## Result

`scope` view, hybrid, before → after:

| Slice | hit@1 | hit@5 | MRR | answered | leaked |
|---|---|---|---|---|---|
| all | 0.847 → 0.918 | 0.949 → 0.990 | 0.895 → 0.952 | 0.673 → 0.755 | 15 → 10 of 42 |
| dev | 0.800 → 0.900 | 0.920 → 0.980 | 0.856 → 0.940 | 0.620 → 0.740 | 7 → 4 of 22 |
| **holdout** | 0.896 → 0.938 | 0.979 → 1.000 | 0.935 → 0.965 | 0.729 → 0.771 | 8 → 6 of 20 |
| ticket key | 0.333 → 1.000 | 0.667 → 1.000 | 0.488 → 1.000 | 0.333 → 1.000 | |
| identifier | 0.812 → 0.938 | 0.875 → 1.000 | 0.839 → 0.969 | 0.688 → 0.938 | |
| absent identifier | | | | | 3 → 0 of 7 |
| near-miss | | | | | 12 → 10 of 21 |
| paraphrase | 0.806 → 0.806 | 0.972 → 0.972 | 0.884 → 0.884 | 0.556 → 0.500 | |

Other suites: `eval/cases.json` MRR 0.785 → 0.899 at hit@5 1.000; the version
suite stays at 1.000; all four M2 variants are unchanged
([m2-ranking](m2-ranking.md)).

Latency, same box, before → after:

| | before | after |
|---|---|---|
| `scope`, 7 collections / 197 chunks, p50 | ~610 ms | 14–30 ms |
| M2 scope, hybrid, p50 | 436 ms | 11 ms |
| one collection of 10,000 chunks, warm | 16.1 s | 0.13 s |
| same, first query of a process | 16.6 s | 3.2 s |

## What was wrong

1. **Loading.** Every query re-read every collection, and LlamaIndex decodes the
   stored vectors float by float: about 80% of the time. The ONNX session was
   rebuilt per query as well.
2. **Identifiers only counted in backticks.** `OPS-152` typed bare ranked the
   ticket third, behind tickets that share no more than the prefix.
3. **Rare words were worth a tie-break.** Nothing absolute said "this hit uses
   none of the question's distinctive words", so a near-miss and a real answer
   with the same cosine were indistinguishable.

The fixes are described in [core-search-ranking](../tech/core/core-search-ranking.md)
and [core-performance](../tech/core/core-performance.md). The latency step alone
was checked against the old code on 47 queries in both modes: identical results,
scores within 4.4e-16.

## Tried and left out

- **Blending a document's title vector into its chunks at query time** gained one
  dev case; not worth a second meaning for "cosine".
- **Coverage over the whole document** instead of the chunk lowered MRR on
  `eval/cases.json` from 0.895 to 0.803: long documents cover everything.
- **Coverage weights above 0.15** started to trade rank for confidence.

## Limits

- The corpus is synthetic and its author also wrote the judgments and the ranking
  change. Judgments were frozen before any ranking experiment, but the near-miss
  and absent-identifier negatives were added after a first baseline run.
- Holdout was looked at before the last changes (the bare-identifier rule and the
  fixes from code review), and not used to choose them. It did not move with them.
- 42 negatives and 48 holdout answers are small: one case moves a slice by ~0.02.
- **Near-misses still leak half the time.** "How do I revoke a partner API key"
  finds the page about partner API keys, which never says how. Neither cosine nor
  word overlap can see that; a cross-encoder or an answer check could.
- Paraphrases rank no better, and are slightly worse on confidence: a question that
  shares no words with its answer now loses up to 0.04.
- Stop words and stemming are English. Other languages keep cosine and exact
  identifiers, if a space or backticks set those off, and gain little from coverage.
