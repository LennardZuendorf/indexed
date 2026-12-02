---
type: report
updated: 2026-12-02
---

# The abstention floor on a real corpus

Measured 2026-12-02 on this box (arm64, Linux 6.12, Python 3.13.5, 4 CPU) over the
**dogfood scope** — the repository's own committed search scope
(`indexed.toml`: `wiki` + `issues` + `code`), 1 071 documents and 25 132 chunks:

| collection | reader | engine | documents | chunks |
|---|---|---|---:|---:|
| `wiki` | `localFiles` (`/workspace/wiki`) | v1, FAISS `IndexFlatL2` | 182 | 8 601 |
| `issues` | `github` (`LennardZuendorf/indexed`, open, with comments) | v1, FAISS `IndexFlatL2` | 35 | 275 |
| `code` | `localFiles` (this repository) | v1, FAISS `IndexFlatL2` | 854 | 16 256 |

Every collection embeds with `all-MiniLM-L6-v2`. Nothing here is synthetic: the
documents are a working knowledge base, real GitHub issues and the source of
this project, and the queries are questions a person actually asks it.

## Why this measurement exists

`[core.v1.search] min_relevance` shipped at `0.60`, pinned in a test to
`eval/m2/cases.json`'s `abstention_floor` — the floor the M2 ranking benchmark
froze *before* comparing variants. On a real corpus it behaves as a wall:

```console
$ indexed index search "why does the abstention floor default to 0.6" --json
  sources: {wiki: ok, issues: ok, code: ok}   counts: {"documents": 0, "hits": 0}
  abstained: true, min_relevance: 0.6

$ indexed index search "why does the abstention floor default to 0.6" --json --min-relevance 0
  code 0.5057 | Abstention floor
  wiki 0.5016 | Zero-match now abstains, and the floor is a published policy
  code 0.4797 | Abstention: one relevance floor over two engines
```

The answer was in the corpus, three times over, at ~0.50. The failure mode is the
bad one: an agent reads `documents: 0` as *the knowledge is absent*.

## Method

Twenty queries, ten answerable (each has a document in the scope that answers it)
and ten not, run with the floor off (`--min-relevance 0 --limit 5`) so every
retrieved candidate is visible; the recorded number is the **best per-hit unified
relevance** the query reached. Reproduction:

```bash
for q in ...; do uv run indexed index search "$q" --min-relevance 0 --limit 5 --json; done
```

The full script and the raw payloads are not committed (they are a machine-local
measurement); the queries and every number they produced are below.

## The answerable distribution — every answer is under the shipped floor

| # | query | best relevance | top document |
|---|---|---:|---|
| 1 | why does the abstention floor default to 0.6 | 0.5057 | `code` / Abstention floor |
| 2 | how do I expand a search hit into surrounding context | 0.5856 | `code` / Chunk object |
| 3 | what does the committed search scope contain | 0.5767 | `code` / freshness[] |
| 4 | why did a card worktree build its own virtualenv | 0.5168 | `wiki` / Why worktrees accumulate |
| 5 | how is a collection reported when it holds no vectors | 0.5582 | `code` / results.py |
| 6 | what does the freshness verdict say when history was rewritten | 0.4834 | `code` / freshness.py |
| 7 | how is a hit relevance computed for a squared L2 distance | 0.5525 | `code` / test_search_abstention.py |
| 8 | which issue fixed the limit changing a hit's relevance | 0.4714 | `code` / test_fusion_depth.py |
| 9 | how does BM25 fusion score a candidate in v2 | 0.5763 | `code` / config_models.py |
| 10 | what happens when a name in indexed.toml is missing from the store | 0.5931 | `issues` / What it supersedes |

min **0.4714**, median **0.554**, max **0.5931**. Ten of ten sit below `0.60`.

## The unanswerable distribution — where the floor does *not* help

| # | query | best relevance | what it retrieved |
|---|---|---:|---|
| 11 | what is the refund policy for annual enterprise plans | 0.4026 | `wiki` / a withdrawn note |
| 12 | how do I configure the Kubernetes ingress controller for staging | 0.3508 | `code` / connector.py |
| 13 | what is the capital of Mongolia | 0.2050 | `code` / test_search_workspace_scope.py |
| 14 | how do I bake sourdough bread at home | 0.2258 | `wiki` / batch.sh |
| 15 | which football team does Lennard support | 0.4202 | `wiki` / Maintenance lane |
| 16 | how do I set up a Postgres replication slot for logical decoding | 0.3253 | `code` / runner.py |
| 17 | what is the weather in Stockholm tomorrow | 0.2444 | `wiki` / Shiplog market evidence |
| 18 | how do I renew a Swedish passport | 0.2648 | `code` / Publication refresh |
| 19 | what does the enterprise plan cost per seat | 0.3950 | `wiki` / 4. Price anchor |
| 20 | which Python version does Django 5.0 require | **0.6432** | `code` / .python-version |

min **0.2050**, median **0.338**, max **0.6432**. Nine of ten sit at or below
0.4202; the tenth is a lexical coincidence, not a retrieval failure: this corpus
genuinely contains Python version facts (`.python-version`, `uv.lock`), and a
question about *another project's* Python version matches them at 0.6432 — above
every answerable query in the table above.

**The two distributions interleave.** No single absolute floor separates them:
`0.6432 > 0.5931`, so any floor that rejects the false positive also rejects every
true answer, and any floor that keeps the true answers admits that false positive.

## The sweep — what each candidate value costs

| floor | answerable kept | unanswerable admitted | true answers suppressed |
|---|---:|---:|---:|
| 0.60 (shipped) | 0/10 | 1/10 | **10** |
| 0.55 | 6/10 | 1/10 | 4 |
| 0.50 | 8/10 | 1/10 | 2 |
| 0.47 | 10/10 | 1/10 | 0 |
| **0.45** | **10/10** | **1/10** | **0** |
| 0.42 | 10/10 | 2/10 | 0 |
| 0.40 | 10/10 | 3/10 | 0 |
| 0.35 | 10/10 | 5/10 | 0 |

`0.60` is *dominated*: it suppresses ten true answers and does not even buy
silence — it still admits the one false positive. `0.45` is the highest round
value inside the measured gap (strongest genuine non-answer `0.4202`, weakest
answer `0.4714`): it gives up the same single false positive and keeps every
answer, with a 0.030 margin on both sides.

## The decision

**The product default is `0.45`.** It is not a value chosen to make one query
pass: it is the midpoint of the only gap the two distributions leave, and the
sweep above is the whole justification. A caller who wants silence over recall
raises it (`--min-relevance 0.6` restores exactly the old behaviour); a caller who
wants the nearest neighbours regardless sets `0`.

**The floor now states its cost.** `abstained: true` alone could not tell a
well-calibrated refusal (every candidate far away — #13, #17) from a
miscalibrated one (the answer was the next band down — the dogfood query at
0.60). `indexed.search/1` now carries, exactly when a floor applies:

| key | meaning |
|---|---|
| `suppressed_hits` | hits this search's candidates that the floor removed |
| `suppressed_documents` | documents that lost every hit and therefore vanished |
| `top_suppressed_relevance` | the best relevance among the removed hits (absent when none were removed) |

With them, the old default would have reported `suppressed_hits: 90,
suppressed_documents: 30, top_suppressed_relevance: 0.5057` instead of an
unqualified `documents: 0` — the payload itself would have shown that the floor,
not the corpus, was the reason.

## One constant cannot serve both corpora — so the two constants diverge

The M2 golden set and this corpus disagree about where the line is, and the
disagreement is structural, not a measurement error:

- **M2 (synthetic, 24 documents, 27 cases):** answerable answers reach down to
  `0.5619` and the closest negative probe reaches up to `0.5938` under hybrid
  ranking. A floor of `0.60` keeps every negative out and pays for it with three
  dense code answers ([M2 ranking](m2-ranking.md)). The v2 weights
  (`LEXICAL_TIE_BREAK = 0.02`, `IDENTIFIER_BONUS = 0.15`) were *derived from that
  margin* — see [core-search-ranking](../tech/core/core-search-ranking.md).
- **A real corpus (1 071 documents):** the whole answerable band is `0.47–0.59`
  and nine of ten negatives are `≤ 0.42`. A floor of `0.60` keeps everything out.

The harness's number stays exactly where it was: `eval/m2/cases.json` keeps
`abstention_floor: 0.6`, and `indexed.eval.mixed_scope` applies it explicitly, so
every published M2 number (hybrid MRR 0.9545) remains comparable with itself.
What changes is that the *product* default is no longer pinned to it — the pin
that kept the two honest while there was one corpus became the bug once there
were two. The test that held the pin now asserts the divergence instead
(`tests/unit/indexed/mcp/test_search_abstention.py`).

Consequence to state plainly: on the M2 corpus the *product* would now admit a
negative probe that sits between `0.45` and `0.60`. That is the same trade this
report makes for real corpora in the other direction, and it is why the harness
number is labelled harness-only from here on.

## The structural alternative (not built here)

A constant is the wrong shape for this judgment, because the answer depends on
how close a corpus's unrelated material sits to its material. The fix, when it is
worth a cycle, is **calibration recorded at build time**: at index time, embed a
fixed set of ~20 out-of-domain probe questions, run them against the collection,
and record `p95` of their best relevance in the manifest as
`floor.calibrated`. The default floor for that collection would then be
`manifest.floor.calibrated + margin`, per collection and per engine, instead of
one number for every corpus. The payload already has the shape to carry it
(a per-source floor beside the per-source hit counts); it needs the build step
and a re-run of the M2 harness under calibrated floors before it could replace
the constant.

Until then: one measured default, its cost on the payload, and the M2 harness
labelled as harness-only.

## Acceptance

- `tests/system/test_abstention_floor_real_corpus.py` runs on a frozen corpus of
  real documents copied verbatim from this repository
  (`tests/fixtures/abstention-floor-corpus/`): the answerable query
  "how do I tell an abstention from a search that matched nothing" returns its
  `search-output.md` section at the default floor, abstains at `0.60`, and the
  unanswerable probes still abstain — reporting the suppressed counts.
  On the old default the first of those was red (`assert True is False`).
- `tests/unit/indexed/mcp/test_search_abstention.py` pins the three cost keys and
  the product/harness divergence.
