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
snapshot has no export (INFO — the ordinary case for a repository that publishes
none) or the export will not load (WARNING, carrying the exception). A fallback
is never silent, because a silently-failing optimisation is worse than none.
The runtime lives in `utils/` because `core.v1` and `core.v2` may not import each
other.

**Shipping a pre-fetch is not shipping an upgrade.** A cache populated before
the export joined the load set carries no `onnx/` directory, and
`is_model_cached` (rightly) short-circuits `ensure_model` — so that install would
keep the torch price on every one-shot search forever. `ensure_onnx_export`
completes such a cache with one targeted fetch of `onnx/model.onnx`, called from
`ensure_model`'s cached path and from `indexed init` even when the weights are
cached. It is best-effort and never raises: `HF_HUB_OFFLINE`, a corrupt cache
(`_resolve_snapshot_path` disagreeing with the predicate) or a repository that
publishes no export all leave the torch backend in place with an INFO line
saying so. `--force` is now only for repairing a broken download, not for
acquiring the export.
