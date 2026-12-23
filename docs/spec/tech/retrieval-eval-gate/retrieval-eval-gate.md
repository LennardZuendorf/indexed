---
type: tech
updated: 2026-12-23
applies: [.github/workflows/ci.yml, scripts/eval_ab_run.py, scripts/benchmark_ab.py, "eval/**", "src/indexed/eval/**"]
---

# Retrieval Evaluation Gate

The `eval` job of `ci.yml` measures the merge's first parent and its PR merge
result in one job. It fetches immutable SHAs with depth 3. The merge commit's own
first parent is the measured base, never the event payload's older snapshot; the
job requires two parents ending in the PR head, then verifies each measured HEAD. Each side uses its own
detached worktree and
`uv sync --locked` environment. Dispatch measures its captured revision twice;
it never resolves a moving branch tip. The common launcher is captured once
from the merge result and runs by absolute path through each side's own Python.

Before either side parses, the job pins one absolute Hugging Face cache and
acquires the embedding and parser tokenizer models. It loads the tokenizer
locally, verifies its vocabulary against model config, and constructs the
token-aware HybridChunker; a failure blocks both measurements. The cache and model snapshot identities are logged. Both sides
inherit the same cache while retaining their own locked dependencies.

`scripts/eval_ab_run.py` calls the side's existing `run_eval(connector_factory=...)`
API. It loads only the shared `eval/canonical.py` helper by explicit file path.
The side retains its own evaluator runner, core, parser, connectors and lock.
Actual import origins must be inside that side. Reports record full engine and
harness SHAs, lock digest, common-file digests and whether instrumentation
matches its captured commit. Local uncommitted instrumentation says so. Report outputs reject nonregular
paths with `lstat` and use exclusive temporary descriptors plus atomic replacement.

The evaluator-only converter replaces recognized generated leading absolute
code/plaintext path context with `eval/corpus/<relative path>`. It preserves
authored body occurrences, headings, chunk boundaries, IDs and physical
URLs/metadata. The default local evaluator uses the same canonical factory;
explicit custom factories remain supported. Effective configuration records
`input_context_policy=eval-corpus-relative-v1` (or `custom`).

`environment.converter_inputs` hashes normalized converter chunks with the
boundary label `normalized-converter-chunks`. It does not claim to capture
post-engine embedding inputs. Equal digests are checked during same-source
stability validation; intentional parser/engine changes may change inputs.

## When the configuration is the diff

Comparing the base revision with the head is right when the code changed and
the retrieval configuration did not. It is wrong by construction when the
configuration *is* the change: the base revision measured the previous default
and the head measures the proposed one, so their difference spans two eras
rather than one switch.

**A configuration change is judged against the same code under both
configurations, never across revisions.** After the two measurements the job
asks `scripts/benchmark_ab.py --diff-config`. When the effective configurations
differ it measures the merge result a **second** time — same worktree, same
`uv sync --locked` environment, same `GIT_COMMIT`, only the configuration
moved — passing `--config-from <captured base report>`.
`scripts/eval_ab_run.py` rebuilds the recorded configuration through the head's
own schema (`indexed.eval.runner.replay_config`, knobs by name; a diff that
introduces a knob declares in `REPLAY_FROM_RECORDED` how the recorded previous
configuration reaches it) and refuses to write the report when the measurement
did not land in that configuration, so a "previous configuration" that the head
cannot express is never silently measured as the new one.

The comparator then gates the second head measurement against the head — the
delta the diff proposes — and records `comparison: "configurations"` plus the
settings that moved in `eval-ab.json`, the job summary and the PR comment. An
ordinary PR answers `false` to `--diff-config` and pays nothing for the extra
measurement. A configuration change without that second head measurement is
still refused; the message names the missing measurement and the settings that
moved instead of calling it drift.
