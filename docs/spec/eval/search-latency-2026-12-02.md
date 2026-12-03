---
type: report
updated: 2026-12-03
---

# Search latency on the real dogfood scope

Measured 2026-12-02 on this box (arm64, Linux 6.12.111, Python 3.13.5, 4 vCPU,
7.8 GB RAM, 3.8 GB of 4 GB swap in use, other agents running) over the scope
this project actually searches: `/workspace/indexed.toml` → `wiki` + `issues` +
`code`. **1 075 documents / 25 226 chunks** (wiki 186/8 695, issues 35/275,
code 854/16 256 — read from the collection manifests, not from a payload). The
document count drifts as the repo changes; the latency figures below do not.

## What prompted it

A first-time sub-session reported **75.2 s** for one
`indexed index search "How does an MCP request get its collection scope" --compact`
against a published **161 ms p50** ([eval/m2-ranking](m2-ranking.md)). A factor
of ~470 between the benchmark and a real user means one of the two numbers is
measuring something the user never sees.

## Answer: the 75 s was cold start, not the search

**The search was never the problem.** A one-shot CLI process spends most of its
time importing the embedding stack. Timed phase by phase in one fresh process,
on the real scope, at load average 3.5 on this 4-vCPU box:

| phase (one fresh process, in this order) | wall clock |
|---|---|
| `import indexed.core.engine` | 0.084 s |
| **`import sentence_transformers` (torch + transformers + sklearn + accelerate)** | **2.417 s** |
| `load_model()` — the weights themselves | 0.097 s |
| `import indexed.cli.app` (typer, rich, commands) | 0.041 s |
| first CLI search (builds the 3 searchers) | 0.279 s |
| second CLI search, warm | 0.039 s |
| **total in process** | **2.957 s** |

End to end the same command is **3.36–3.93 s** as a subprocess (three runs), the
difference being interpreter start and teardown. So on a quiet box roughly 80 %
of a one-shot search is library import, 3 % the weights, 10 % the first search
building its searchers, and 1 % the query itself. The weights are cheap; `torch`
is not.

The split moves with load, so quote a range rather than one run: the same
sequence on this box at load average 11 put `import sentence_transformers` at
6.357 s and the in-process total at 7.271 s — still ~87 % import. The point is
the ratio, and it does not change.

The same import re-paged from a cold page cache is several times worse, and it is
CPU-bound and cache-bound, so it degrades exactly when another job is running.
Saturating this 4-vCPU box with four burners took a cold one-shot search from
3.36-3.93 s to **4.79 s**; dropping the page cache as well (root, not repeatable
from this session) took it to **16.4 s**, and a cold search that overlapped the
background `indexed index update code` — 16 256 chunks, 80 s+ — was observed at
13.0 s with the original user report at **75 s**. So: contention alone costs
tens of percent, and contention plus a cold page cache costs 4-5×. The import is
starved, not the retrieval, which stays ~0.04 s.

That is a real user-experience problem and it is **not** fixed here — it needs
an embedding backend that does not import `torch` (the ONNX weights are not
shipped in the model snapshot, so the ONNX path fails today) or a long-lived
process that pays the import once. Do not read this report as "cold start is
fine".

*Fixed on 2026-12-03 by the ONNX export — see
[the follow-up](#2026-12-03-the-cold-start-is-gone-torch-never-loads) below.*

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
| call 1 / 2 / 3 (wall clock) | 2.722 / 0.083 / 0.079 s | 2.566 / 0.052 / 0.052 s |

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

**Wall clock on this VM is noisy** (other agents share the 4 vCPU): repeated
runs of the same measurement gave 0.052 s, 0.019 s and 0.11 s for the second
search on the fixed code, against 0.079–0.146 s before it. On 25k chunks with a
warm page cache the redundant reload costs tens of milliseconds, so a wall-clock
bound alone would not have caught it — a 2 s budget passes on the broken code.
The invariant that does not move is the read count: **3 FAISS opens per query
before, 3 in total after.** (The reload is linear in corpus size, which is the
part that does not stay in the noise.)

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
returned — **it is a 35-document collection of open issues competing against 854
code and 186 wiki documents, so it is outranked and then floored.** When it does
keep hits it is the weakest source by 0.09–0.24 unified relevance.

Ranked, not missing: with `-c issues --min-relevance 0` the same queries return
ten documents every time. Their best scores are **0.4488** (MCP scope),
**0.3772** (worktree venv) and **0.2358** (abstention floor) against a 0.45
floor. So "issues never surfaces" is two different facts: on the MCP-scope
question it is floored by 0.0012, and on the other two it is genuinely a weak
match — a 35-issue corpus has little to say about how the code works. The floor,
not the collection, decides which of those a user sees.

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
**3.4–6.3 s for a cold one-shot CLI** (mostly `import sentence_transformers`,
paid once per process; 13–16 s under a concurrent `index update`, and one 75 s
reading was observed under load) and **~40–120 ms per query once a process is
warm**. The report now says so.

## Reproduce

```bash
# cold one-shot, three times, on the real scope (from the project root)
for i in 1 2 3; do time uv run indexed index search "How does an MCP request \
  get its collection scope" --json > /dev/null; done

# `issues` is ranked, not missing: its raw best score, floor disabled
uv run indexed index search "How does an MCP request get its collection scope" \
  -c issues --min-relevance 0 --json | grep relevance | head -3

# steady state: the second search in one process must not re-read the index
uv run pytest tests/system/test_search_steady_state.py -q
```

The three-call numbers were taken through the CLI itself (`typer.testing.CliRunner`
invoking `indexed --log-level ERROR search … --json` twice in one interpreter,
cwd `/workspace`), counting `DiskPersister.read_faiss_index` and
`SearchService` constructions around each call. Going through the CLI matters:
`indexed.core.engine.search(configs=None)` enumerates *every* on-disk collection
(14 on this box, including test fixtures), while the CLI resolves the three in
`/workspace/indexed.toml`. A phase split taken through the facade therefore
times a different, larger scope.

## 2026-12-03: the cold start is gone, torch never loads

The report above ended on "needs an embedding backend that does not import
`torch`, or a long-lived process that pays the import once". The first one
shipped: `core/v1/.../embeddings/onnx_encoder.py` runs the model repository's
own `onnx/model.onnx` (fp32) on `onnxruntime` + `tokenizers`, and `load_model`
returns it whenever the cached snapshot holds a pipeline it can reproduce
exactly (Transformer → mean Pooling → Normalize). Nothing in the query path
imports `torch`, `transformers` or `sentence_transformers`.

Same box, same command, same scope (1 075 documents / 25 226 chunks), one fresh
interpreter per run, after the change:

| what | wall clock |
|---|---|
| cold one-shot CLI, 3 runs | **0.664 s / 0.549 s / 0.543 s** (median 0.55 s; 0.54-0.77 s across repeated sets) |
| `--json` payload | **byte-identical** to the torch run (`sha256 c4a48dc9…`, 12 documents) |

Import cost of what replaced the framework, measured in a fresh process:
`numpy` 0.036 s + `tokenizers` 0.004 s + `onnxruntime` 0.026 s + `faiss` 0.022 s
= **0.088 s**, against 2.185 s for `sentence_transformers` (of which `torch` is
0.539 s, `sklearn` 0.30 s, `transformers` the rest).

**The vectors are the same vectors, not similar ones.** ONNX mean-pools over the
attention mask and L2-normalizes; against `SentenceTransformer.encode` on the
same snapshot the maximum absolute difference is **1.5e-7** over a sample
(cosine 1.0, per-row max 1.2-1.5e-7), and token ids match the transformers
tokenizer exactly. Two nets pin it: a unit test compares the vectors, and
`tests/system/test_cold_search_budget.py` compares the **ranked document ids** of
a subprocess search against the torch pipeline's on the frozen real corpus — so
a faster encoder that ranks differently fails rather than ships.

**What it costs.** The fp32 export is 90 MB on top of the 88 MB of safetensors,
so `indexed init` now pre-fetches ~180 MB instead of ~88 MB. Quantized exports
exist (`onnx/model_qint8_*`, ~23 MB) and are deliberately not used: they are
smaller and faster but produce different vectors, which is the one thing this
change must not do. The refusal is structural — `find_onnx_snapshot` returns
`None` for any pipeline this encoder cannot reproduce (a CLS or max pooler, a
`Dense` head), and the torch path serves that request at the old price.

**Existing caches are completed, not left slow.** `ensure_onnx_export` fetches
just the export when a cache predates it, and `indexed init` calls it even when
the weights are already cached — an install from before this change gets the
fast path by running the command it already documents for model downloads. A
box with no export (offline, or a model repository that publishes none) keeps
working through torch.

**The acceptance net.** `tests/system/test_cold_search_budget.py` invokes the
real CLI in a fresh interpreter (subprocess, never `CliRunner`) against
`tests/fixtures/abstention-floor-corpus/` and asserts a median under 1.5 s. On
the pre-change tree it measures **3.54 / 3.66 / 4.09 s** and fails; on this tree
it passes at 0.5-0.8 s. The bound is stated for this machine class (arm64, 4
vCPU, 8 GB, warm page cache, no competing job) — corpus size does not move the
number, which is why a 5-document fixture is a fair measurement of a
1 075-document command.
