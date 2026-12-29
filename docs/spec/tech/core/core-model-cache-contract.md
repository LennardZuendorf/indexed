---
type: tech
updated: 2026-12-27
applies: "src/indexed/core/**, src/indexed/utils/onnx_embedding.py"
---

# Model cache contract

**Files:** `src/indexed/core/model_cache.py`,
`src/indexed/core/v2/embedding/local.py`, `src/indexed/core/v2/embedding/onnx.py`,
`src/indexed/utils/onnx_embedding.py`, `src/indexed/core/model_acquisition.py`

The embedding model lives in the shared HF hub cache
(`models--<org>--<name>/snapshots/<rev>/`). `_get_hf_cache_dir` resolves it as
`huggingface_hub` does: `HF_HUB_CACHE` > `HUGGINGFACE_HUB_CACHE` > `HF_HOME/hub`,
where `HF_HOME` defaults to `$XDG_CACHE_HOME/huggingface`, else
`~/.cache/huggingface`, with `~` and `$VARS` expanded. A test compares it with the
installed library. Before an uncached local model loads, `build_embed_model` logs one
`Downloading embedding model X (first use)…` warning to stderr (none when offline).
A model counts as **cached** only when a snapshot holds a real weights file
(`model.safetensors` / `pytorch_model.bin`, resolving to a completed blob) — hub
symlinks a snapshot file only once its blob completes, so an interrupted download
leaves config/tokenizer files WITHOUT weights, and a weights-blind "any file"
check would pin the load offline (`local_files_only=True`) and then fail on the
missing weights — one interrupted download bricks every embedding op until a
manual re-download. `core/model_cache.py`
holds the one check (`is_model_cached`) and the v2 embedder imports it.

**Predicate and loader are one selection.** `_select_cached_snapshot` decides
both what counts as cached and which snapshot the embedder loads, with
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
that matters. `build_embed_model` loads `<snapshot>/onnx/model.onnx` through onnxruntime, and
falls back to `HuggingFaceEmbedding` only when the
snapshot has no export or the export will not load (WARNING, carrying the
top-up's outcome and the `indexed init` remedy). A fallback is never silent,
because a silently-failing optimisation is worse than none.
The runtime lives in `utils/` because it is a leaf with no engine imports.

**The export is the Transformer; the pipeline behind it is the repository's.**
`modules.json` names what runs after the graph, and the runtime applies those
modules in numpy instead of assuming mean pooling: `Pooling` (mean, cls, max,
mean/sqrt(len), and any concatenation of them in sentence-transformers' own
order), a `Dense` head (`x @ W.T + b` plus its configured activation, weights
read from the module's own `model.safetensors`), and `Normalize`. The Dense head
is the reason this exists: distiluse is 768→512, so refusing the export left
every Dense-head user paying the 2.3 s torch import on every search forever while
`indexed init` fetched an export nothing could use. On the real distiluse
snapshot the two backends agree to 1.4e-7 max abs difference, cosine 1.0,
identical norms and identical ranking, at the head's 512 dimensions — measured,
not assumed. What the runtime cannot reproduce exactly is refused rather than
approximated, and that model keeps torch: weighted-mean/last-token pooling,
prompt-exclusive pooling, a residual or GELU head, a head published only as
`pytorch_model.bin` (reading it would import torch), a registry out of pipeline
order, or shapes that disagree with their config. `pipeline_check` answers
"refused or not" without loading a head — it reads the safetensors *header* for
shapes — so the check stays cheap on the load path.

**The runtime copies the caller's defaults, not just the maths.** ST's
`encode(normalize_embeddings=False)` is its default, and the runtime keeps it: a model
that ships `Normalize` is normalised by its own pipeline, while distiluse (no
`Normalize` module) must not be normalised behind the caller's back. core.v2
configures `HuggingFaceEmbedding(normalize=True)`, so its ONNX wrapper asks for
normalisation explicitly. One runtime, two documented contracts — never a silent
third vector space.


**Shipping a pre-fetch is not shipping an upgrade.** A cache populated before
the export joined the load set carries no `onnx/` directory, and
`is_model_cached` (rightly) short-circuits `ensure_model` — so that install would
keep the torch price on every one-shot search forever. `ensure_onnx_export`
(and the snapshot-level `model_acquisition.fetch_onnx_export` beneath it)
completes such a cache with one targeted fetch of the export, called from
`ensure_model`'s cached path and from `indexed init` even when the weights are
cached. `--force` is now only for repairing a broken download.

**The export self-heals on the path that pays for it, one file at a time.** The
miss that costs the user is the *search*, and a user who never re-runs `init`
would never reach the repair — so the backend-selection path does it too:
`_build_onnx_embed_model` (which also covers a
cache a torch-only download left behind — core.v2's first `create` goes through
transformers, not through the allow-list, and v2 runs the same top-up after it,
so the next search is export-ready). The fetch is ONE `snapshot_download`
restricted to `ONNX_EXPORT_PATTERNS` (`onnx/model.onnx`, `onnx/model.onnx_data`)
— never the weights the cache already holds — pinned to the cached revision so
the Hub cannot move `refs/main` onto a snapshot that has the export but not the
weights. It is best-effort: a single attempt behind a bounded TCP probe of the
Hub (the client retries a refused connection five times with backoff — measured
27 s on a dead network), never an exception, never a re-download; an unreachable
Hub is logged at INFO with the torch backend left working. An explicit call
(`indexed init` via `ensure_onnx_export`) forces past a recorded miss, because
that command is the repair; the implicit search path waits it out. A miss — the
repository publishes none, or no route to it — is stamped next to the snapshot
(`.indexed-no-onnx`, 6 h) because a CLI search is a fresh process and nothing in
memory lasts; offline mode (`HF_HUB_OFFLINE` / `TRANSFORMERS_OFFLINE`) is never
stamped. `get_cache_info` reports `onnx_export` per model (shown on
`indexed init`), so which backend a cache actually gets is inspectable rather
than inferred from a stopwatch.
