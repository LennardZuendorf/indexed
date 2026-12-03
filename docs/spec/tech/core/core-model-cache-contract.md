---
type: tech
updated: 2026-12-03
applies: "src/indexed/core/**, src/indexed/utils/onnx_embedding.py"
---

# Model cache contract

**Files:** `src/indexed/core/v1/engine/indexes/embeddings/model_manager.py`,
`src/indexed/core/v2/embedding/local.py`, `src/indexed/core/v2/embedding/onnx.py`,
`src/indexed/utils/onnx_embedding.py`, `src/indexed/core/model_acquisition.py`

The embedding model lives in the shared HF hub cache (`HF_HUB_CACHE` >
`HF_HOME/hub` > `~/.cache/huggingface/hub`, `models--<org>--<name>/snapshots/<rev>/`).
A model counts as **cached** only when a snapshot holds a real weights file
(`model.safetensors` / `pytorch_model.bin`, resolving to a completed blob) — hub
symlinks a snapshot file only once its blob completes, so an interrupted download
leaves config/tokenizer files WITHOUT weights, and a weights-blind "any file"
check would pin the load offline (`local_files_only=True`) and then fail on the
missing weights — one interrupted download bricks every embedding op until a
manual re-download. v1 (`is_model_cached`) and core.v2 (`_is_model_cached`)
carry identical semantics (a parity test keeps them in lockstep).

**Predicate and loader are one selection.** v1's `_select_cached_snapshot` is the
single source for both `is_model_cached` and `_resolve_snapshot_path`, and
`load_model` loads THAT snapshot path (not the repo id) with
`local_files_only=True` — so "cached" always means "loadable offline" and a
config-only residue can never be reported as a false cached success. refs/main
names the active revision; with none, the first weights-bearing snapshot wins.

**Pre-download is the load set, not the repository.** `ensure_model` passes
`_MODEL_ALLOW_PATTERNS` to `snapshot_download` — safetensors weights, the fp32
ONNX export (`onnx/model.onnx`), the tokenizer artifacts, the
sentence-transformers module payloads and the model/ST configs — because the
unfiltered repository also publishes OpenVINO, TF, Rust, quantised-ONNX and
torch-`.bin` variants no Indexed path loads (measured 2026-11-16 on a clean
`HF_HOME`: 889 MB for the full snapshot vs 88 MB for the torch-only set). The
export is on the list because it is no longer optional: the set is ~178 MB — the
88 MB of weights plus the 90 MB export — and the export is what a first search
actually runs.

**ONNX is the backend; torch is the fallback.** A CLI search is one process per
invocation, so the embedder's *import* is the product's latency:
`import sentence_transformers` costs 2.3 s with a warm page cache and 16–34 s
cold, out of a 2.8–16 s first search, while `onnxruntime` + `tokenizers` import
in 63 ms. `utils/onnx_embedding.OnnxEmbeddingModel` runs the same graph and
reproduces the torch vectors to 1.8e-7 max abs difference (identical ranking on
the parity fixture), so swapping it changes no stored or query vector in any way
that matters. Both engines prefer it — v1's `load_model` and core.v2's
`build_embed_model` load `<snapshot>/onnx/model.onnx` through onnxruntime, and
fall back to `SentenceTransformer` / `HuggingFaceEmbedding` only when the
snapshot has no export or the export will not load (WARNING, carrying the
top-up's outcome and the `indexed init` remedy). A fallback is never silent,
because a silently-failing optimisation is worse than none.
The runtime lives in `utils/` because `core.v1` and `core.v2` may not import each
other.

**The export self-heals, one file at a time.** A cache that predates the export
rule, or one a torch-only download left behind (core.v2's first `create` goes
through transformers, not through the allow-list), holds weights but no
`onnx/model.onnx`; without help it pays the torch import on every query forever,
and the only remedy used to be `indexed init --force` re-downloading the whole
~178 MB set. So the backend-selection miss path calls
`model_acquisition.ensure_onnx_export`: ONE `snapshot_download` restricted to
`ONNX_EXPORT_PATTERNS` (`onnx/model.onnx`, `onnx/model.onnx_data`) — never the
weights the cache already holds — pinned to the cached revision so the Hub cannot
move `refs/main` onto a snapshot that has the export but not the weights. It is
best-effort: a single attempt behind a bounded TCP probe of the Hub (the client
retries a refused connection five times with backoff — measured 27 s on a dead
network), never an exception, never a re-download; an unreachable Hub is logged
at INFO with the torch backend left working. `ensure_model` runs the same top-up
in its cached branch — forcing past a recorded miss, because an explicit
`indexed init` is the repair command — so plain `indexed init` fixes a
pre-existing cache; core.v2 runs it after its own download, so a first `create`
leaves the cache export-ready for the next search. A miss — the repository
publishes none, or no route to it — is stamped next to the snapshot
(`.indexed-no-onnx`, 6 h) because a CLI search is a fresh process and nothing in
memory lasts; offline mode (`HF_HUB_OFFLINE` / `TRANSFORMERS_OFFLINE`) is never
stamped. `get_cache_info` reports `onnx_export` per model (shown on
`indexed init`), so which backend a cache actually gets is inspectable rather
than inferred from a stopwatch.
