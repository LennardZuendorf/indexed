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
