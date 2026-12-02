---
type: report
updated: 2026-12-02
---

# Search latency on the real dogfood scope

Measured 2026-12-02 on this box (arm64, Linux 6.12.111, Python 3.13.5, 4 vCPU,
7.8 GB RAM, 3.8 GB of 4 GB swap in use, other agents running) over the scope
this project actually searches: `/workspace/indexed.toml` → `wiki` + `issues` +
`code`. **1 088 documents / 25 226 chunks** (wiki 186/8 695, issues 35/275,
code 867/16 256 — read from the collection manifests, not from a payload).

## What prompted it

A first-time sub-session reported **75.2 s** for one
`indexed index search "How does an MCP request get its collection scope" --compact`
against a published **161 ms p50** ([eval/m2-ranking](m2-ranking.md)). A factor
of ~470 between the benchmark and a real user means one of the two numbers is
measuring something the user never sees.

## Answer: the 75 s was cold start, not the search

**The search was never the problem.** A one-shot CLI process spends almost all
of its time importing the embedding stack. Timed phase by phase in one fresh
process, on the real scope:

| phase (one fresh process, in this order) | wall clock |
|---|---|
| `import indexed.core.engine` | 0.230 s |
| **`import sentence_transformers` (torch + transformers + sklearn + accelerate)** | **6.357 s** |
| `load_model()` — the weights themselves | 0.210 s |
| search, model already loaded | 0.474 s |
| **total** | **7.271 s** |

So the split is roughly **87 % interpreter-and-library import, 3 % weights,
6 % the search**. The weights are cheap; `torch` is not.

That number is measured on a quiet moment. The same import re-paged from a cold
page cache on a busy box is several times worse, and it is CPU-bound and
cache-bound, so it degrades exactly when another job is running. The original
75 s reading came from a search that overlapped a background
`indexed index update code` rebuilding 16 256 chunks: the import was starved,
not the retrieval. A search under one concurrent embedding job went from 2.8 s
to 13.0 s in the same conditions, and 16.4 s with the page cache dropped.

That is a real user-experience problem and it is **not** fixed here — it needs
an embedding backend that does not import `torch` (the ONNX weights are not
shipped in the model snapshot, so the ONNX path fails today) or a long-lived
process that pays the import once. Do not read this report as "cold start is
fine".

## The per-query defect this did expose

Separate from the cold start, and the part that scales with corpus size:
`indexed.core.engine.search` routed to the functional wrapper, which built a
**new `SearchService` per call** (`core/v1/engine/services/search_service.py`).
That service's `_searcher_cache` is the only real cache in the search path — a
`DocumentCollectionSearcher` holding an mmapped FAISS index and a parsed
document mapping — so it was created and discarded inside a single query.

| same process, same scope, 3 searches | before | after |
|---|---|---|
| `SearchService` constructions | 3 | **1** |
| `faiss.read_index` calls | 9 | **3** |
| warm call 1 / 2 / 3 | 5.383 / 0.123 / 0.116 s | 2.923 / 0.019 / 0.018 s |

Every search re-opened the FAISS index and re-parsed
`index_document_mapping.json` for **every collection in scope**. At 25k chunks
the OS page cache hides it; it is linear in corpus size, which is what turns
0.12 s into a batch job past a few hundred thousand chunks — and the MCP
server, one process answering many requests, paid it on every request while
`mcp/server.py` claimed the cache "already provides the latency win" and
[tech/app/app-mcp-server](../tech/app/app-mcp-server.md) claimed it "reuses the
same `SearchService` as the CLI".

The wrapper is now process-lifetime, keyed by collections root, with a searcher
dropped when its collection's `manifest.json` changes so a rebuilt index is
never served stale. See [tech/core/core-performance](../tech/core/core-performance.md).

**Wall clock on this VM is noisy** (other agents share the 4 vCPU): a second
measurement of the same fix on the same scope, under load, gave 146 ms → 96–112 ms
rather than 123 ms → 19 ms. The invariant that does not move is the read count:
3 FAISS opens per query before, 3 in total after. Treat the milliseconds as
indicative and the counters as the claim.

## `issues` is not silent — it is thinly covered and usually floored

`issues` was reported as never surfacing. It surfaces; those queries did not
reach it. Per-source, from the shipped `--json` payload (floor 0.45, the
shipped default):

| query | wiki kept | issues kept | code kept | best kept relevance (wiki / issues / code) |
|---|---|---|---|---|
| How does an MCP request get its collection scope | 7 | **0** | 30 | 0.544 / — / 0.7087 |
| index create files --exclude is silently ignored | 30 | **4** | 27 | 0.6213 / 0.4976 / 0.6427 |
| the abstention floor hides real answers on a real corpus | 3 | **0** | 4 | 0.5103 / — / 0.5888 |
| search relevance floor | 10 | **4** | 30 | 0.5976 / 0.4924 / 0.5849 |
| hybrid ranking benchmark | 6 | **2** | 30 | 0.5507 / 0.4799 / 0.7221 |
| worktree venv five gigabytes | 18 | **0** | 3 | 0.659 / — / 0.5118 |

`status: ok`, corpus 35 in all six runs. The collection is loaded, ranked and
returned — **it is a 35-document collection of open issues competing against 853
code and 186 wiki documents, so it is outranked and then floored.** When it does
keep hits it is the weakest source by 0.09–0.24 unified relevance.

Two properties of the floor on a real corpus, neither visible on the 24-document
M2 set:

- For the MCP-scope query the best `issues` hit scored **0.4488 against a 0.45
  floor** — out by 0.0012.
- Across all six queries `top_suppressed_relevance` was **0.4467–0.4492**: every
  query has a dense band of chunks sitting just under the threshold. The floor
  is a hard cut whose exact value decides how much of the corpus is visible, the
  same fragility the abstention floor itself exposed
  ([eval/abstention-floor-2026-12-02](abstention-floor-2026-12-02.md)).

## `code` returns documentation before implementation

Confirmed on the MCP-scope query: the top five `code` hits are
`docs/spec/features/mcp-request-scope/{plan,product,tech}.md`,
`docs/spec/tech/app/app-mcp-server.md`, then `tests/unit/indexed/mcp/conftest.py`,
with `src/indexed/mcp/resources.py` sixth. Defensible for "how does this work",
unhelpful for "where is it implemented". The cause is composition, not ranking:
`docs/` lives inside the `code` collection, so spec prose and implementation
compete in one list. Not changed here — it is a corpus-split question.

## What this changes about the published numbers

`161 ms p50` in [eval/m2-ranking](m2-ranking.md) is a **24-document,
warm-process, in-process harness** figure. It is a fair price for a query and a
misleading price for a command. On the real scope the honest figures are
**~4–7 s for a cold one-shot CLI** (mostly `import sentence_transformers`, paid
once per process) and **~20–120 ms per query once a process is warm**. The
report now says so.

## Reproduce

```bash
# cold one-shot, three times, on the real scope (from the project root)
for i in 1 2 3; do time uv run indexed index search "How does an MCP request \
  get its collection scope" --json > /dev/null; done

# the phase split: import vs weights vs search, in one fresh process
# (import sentence_transformers is ~87% of a cold one-shot)

# steady state: the second search in one process must not re-read the index
uv run pytest tests/system/test_search_steady_state.py -q
```

The in-process three-call numbers were taken by calling
`indexed.core.engine.search` three times in one interpreter with the same
`SourceConfig`s the CLI builds, counting `DiskPersister.read_faiss_index` and
`SearchService` constructions around it.
