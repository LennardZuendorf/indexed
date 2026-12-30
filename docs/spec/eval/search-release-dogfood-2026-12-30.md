---
type: report
updated: 2026-12-30
---

# Live ranking smoke

The candidate MCP server searched the existing Indexed repo, spec and issue
collections at checkout `d839a89c9acd504f7bd3213f5c6112ad5c240cf2`. One seeded
repeat measured `issue-scope-policy`, `definition-rank-fusion`, and the
unsupported query `absent-provider`. Each arm used the 0.45 relevance floor,
the same 50,000 UTF-8 byte budget and the same five-document scoring depth.
The neural shortlist was eight documents.

| Mode | Lookup tasks complete | Unsupported query returned hits | Cross-encoder pairs | Median response |
|---|---:|---:|---:|---:|
| Hybrid | 2/2 | Yes | 0 | 5.60 s |
| Exact pre-ranking | 2/2 | Yes | 0 | 5.22 s |
| Neural reranking | 2/2 | No | 24 | 14.78 s |
| Both | 2/2 | No | 24 | 18.72 s |

The two neural modes preserved both judged lookups and abstained on the
unsupported query. Timings came from a shared Cloud host under concurrent
verification load. Three queries in one repeat provide a functional smoke
and candidate evidence for a larger comparison. Keep the options opt-in and
use isolated timing for a release decision.

Use the [live dogfooding runbook](../../../eval/README.md#evidence-coverage-and-live-dogfooding)
to replay the ranking arms. The task file SHA-256 was
`2f2ff4a08c06446addb8d38e63d9c19f08056af4e820cd4402918c5eb8be997d`.

## Candidate-pool trace

A separate instrumented pass on the same three queries verified identical
ordered pre-cap document and chunk identities across the four product arms
and a 24-pair diagnostic arm. The fused pool held 13,668 chunks for the
symbol query, 16,907 for the issue query, and 16,902 for the unsupported
query. Each bounded neural mode scored eight pairs per query and the wider
arm scored 24 per query. All five modes covered both lookup requirements.
Only the neural modes abstained on the unsupported query. The exact-admission
probe found no scoped exact witness outside the fused pool in these cases.

## Installed-wheel comparison

The full twelve-task trace ran against an isolated installation of the
candidate wheel with SHA-256
`72879068e056450cd057d44ff99fd245df4da23e5e6bc7f5b0b3292ef2f7ced7`.
It called the MCP search implementation without the transport. Each case used
the same ordered fused pool across all arms. Per-case pools held 13,375 to
16,966 chunks. The model was `cross-encoder/ms-marco-MiniLM-L-6-v2` at
snapshot `233902d25c440f23af6f7d6e94d2946bac0bee0a`.

| Mode | Required claims delivered | Complete positive tasks | Unsupported queries with hits | Cross-encoder pairs |
|---|---:|---:|---:|---:|
| Hybrid | 11/16 | 6/10 | 2/2 | 0 |
| Exact pre-ranking | 11/16 | 6/10 | 2/2 | 0 |
| Neural reranking | 6/16 | 4/10 | 0/2 | 96 |
| Both | 6/16 | 4/10 | 0/2 | 96 |
| Wider neural shortlist | 6/16 | 4/10 | 0/2 | 288 |

The neural model improved abstention on both unsupported queries and reduced
positive claim coverage by five claims. The eight- and 24-pair shortlists
delivered the same six claims. The exact probe found five scoped witnesses,
all already in the fused pool. Exact pre-ranking matched hybrid coverage.
The two ranking stages remain opt-in. This trace measures delivered search
evidence. The paired developer trial measures the effect on answers and patches.

## Packaged evidence checks

On the frozen evidence fixture, v0.5.0 and the candidate matched on both
surfaces in common default mode. Document recall was 0.7273, span recall was
0.6250, and claim recall was 0.5833. Both completed five of the eight
answerable cases and matched the two expected negative outcomes. The separate
23-case retrieval gate passed with hit rate at five of 1.000 and mean reciprocal
rank of 0.8991 for both wheels.

The candidate replay gave all passage modes the same 16 KiB limit and ordered
lead anchors. The native targeted response produced the same coverage as the
targeted replay.

| Passage mode | Span recall | Claim recall | Complete positive tasks | Median response tokens |
|---|---:|---:|---:|---:|
| Lead | 62.50% | 58.33% | 5/8 | 657.5 |
| One neighbor | 70.83% | 66.67% | 6/8 | 759.5 |
| Targeted | 75.00% | 75.00% | 6/8 | 863 |

Token counts use the pinned MiniLM vocabulary on each complete serialized
response with padding and truncation disabled.

On the request-scope task, the repaired candidate delivered the second
required issue comment in targeted mode with a 16 KiB cap. The installed CLI,
MCP `search`, and MCP `search_collection` each reopened its citation. Case
span recall rose from 0.25 to 0.50 and claim recall from 0.00 to 0.50. The
separate spec claim remained outstanding, so task completion was unchanged.
