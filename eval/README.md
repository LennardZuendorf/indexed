# eval

The retrieval evaluation harness measures document retrieval and delivered
evidence on pinned local corpora. The paired developer trial separately
measures answers and patches on a fixed task set.

## Run

Provision the embedding model with `indexed init`. Provisioning is the
networked step; measurement uses the resulting local cache. Reranking also
needs `cross-encoder/ms-marco-MiniLM-L-6-v2` locally. For example:

```bash
uv run indexed init --model sentence-transformers/all-MiniLM-L6-v2
uv run python -c 'from huggingface_hub import snapshot_download; snapshot_download("cross-encoder/ms-marco-MiniLM-L-6-v2", allow_patterns=["config.json", "model.safetensors", "pytorch_model.bin", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "vocab.txt"])'
```

Set `HF_HUB_CACHE` explicitly when using a separate cache.
Use that same cache for availability checks and actual loads. Real-model tests
capture the intended cache before pytest isolates HOME.

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run indexed-eval run --out /tmp/eval-default.json
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run indexed-eval run --rerank --out /tmp/eval-rerank.json
uv run indexed-eval compare --report /tmp/eval-default.json
uv run indexed-eval compare --baseline eval/rerank-baseline.json --report /tmp/eval-rerank.json
```

The connector suite:

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run python scripts/measure_connectors.py
```

## Develop

The default metric and unit path needs no model, network or credentials:

```bash
uv run pytest tests/unit/indexed/eval -m unit -q
```

Run the dependency-free publisher tests with Node's built-in test runner:

```bash
uv run node --test .github/scripts/eval-comment.test.cjs
```

Check the pinned corpus copies without writing:

```bash
uv run python scripts/build_eval_corpus.py --check
```

Update fixtures or judgments first, review anchors and labels, then regenerate
both reports. Inspect failures and repeat metrics from the saved rankings.
`--write-baseline` writes a local artifact; it does not create a Git commit.
It refuses failures and unverified corpus drift. Commit and push only through
the repository's human gates.

## Layout

| Path | Purpose |
|---|---|
| `eval/corpus/` | 16 flat files: 11 documentation snapshots, three native Python files, and two sanitized issue/PR extracts. |
| `eval/corpus.json` | Corpus identity, per-file hashes, tree hash, and source provenance. |
| `eval/sources/` | Authored sanitized GitHub extracts and their capture metadata/hashes. |
| `eval/cases.json` | 23 judged probes: 19 answerable and four deliberately unanswerable. |
| `eval/baseline.json` | Measured report at the product's default rank order (`hybrid` since #205). |
| `eval/rerank-baseline.json` | Measured hybrid-plus-rerank report over identical cases. |
| `eval/experiment.json` | Report hashes, configuration differences and per-case rank movement between modes. |
| `eval/connectors/` | All nine connector types over a mocked wire: 108 authored documents, 180 judged cases, `report.json` as the committed measurement. |

The held-out mixed corpus in [`m2/`](m2/README.md) has its own README.

## Evidence coverage and live dogfooding

Use the [Quarry fixture](evidence/README.md) to check delivered supporting
passages with frozen inputs and no credentials. It adds a span and claim scorer
alongside the existing document-level retrieval gates. The initial fixture is
for deterministic scoring. Packaged baseline comparisons and timing gates need
separate evidence before a release can be certified.

The [live dogfood harness](dogfood/tasks.json) measures issue, symbol and spec
lookup, cross-source diagnosis and insufficient evidence in the real project.
Copy [its workspace definition](dogfood/indexed.toml) to `indexed.toml` at the
root of a dedicated Indexed checkout. Run `indexed init` in that checkout to
build the declared repo, spec and GitHub collections, and `indexed index update`
to refresh them. The GitHub connector can use `gh` credentials. The file source
excludes the spec tree and eval files. Match `--store` to the collection store
when using a private store.

With the installed Indexed tool environment and models available, run this from
the project root. Add `--skip-rerank` if the cross-encoder is unavailable.

```bash
indexed_eval_python="$(uv tool dir)/indexed-sh/bin/python"
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 \
  uv run --no-project --python "$indexed_eval_python" python eval/dogfood/measure.py \
  --workspace /path/to/dogfood-checkout --passes 3 --out /tmp/indexed-dogfood.json
```

The live harness compares lexical scan, Indexed hybrid, in-pool exact
promotion, and narrow and wide local cross-encoder ranking. It records
per-task results, evidence, returned bytes, warm latency and pair counts.
Keep the definition, task and corpus hashes fixed for ranking comparisons.
Use the [developer trials](developer/) for answer quality and patch outcomes.

Use `--product-ranking` with the candidate wheel to run its installed MCP
hybrid, pre-ranking, reranking and combined modes under the same evidence
budget. The hybrid result includes a separate exact-admission probe over
stored passages absent from the returned documents. This reports potential
evidence availability for exact locators without changing the product results.

For pre-cap candidate IDs, scores, model inputs and a wider shortlist control,
run the same installed search implementation with instrumentation. This probe
uses the local MCP search handler directly and records instrumented timings.
Use the release timing lane to compare transport latency.

```bash
uv run --offline --no-project --python "$candidate_python" python eval/dogfood/product_diagnostics.py \
  --workspace /path/to/dogfood-checkout --wheel /path/to/candidate.whl --out /tmp/indexed-dogfood-trace.json
```

Use `--store` to point the probe at a private copy of the three named collections.
Use `--case` for a targeted probe or `--skip-rerank` for embedding-only inspection.

### Local release check

Run the release check from a checkout with the project tools provisioned. Use
an output directory that does not exist and pass `--exit-code` so Task forwards
the runner's verdict.

```bash
uv run task --exit-code release:check -- --baseline v0.5.0 --jobs 4 --out /tmp/indexed-release-check
```

The runner writes `manifest.json`, `summary.json`, `summary.md` and per-lane
logs. It returns 0 for a complete pass, 1 for a verified failure, and 2 when
required verification is incomplete. Missing local models or host binaries
are visible as blocked lanes. Install the same pinned OpenCode version used
by CI before the offline run. Provision build and locked dependency caches,
the model snapshots, and the lint tools before disconnecting. Use the same
machine and resolved baseline for release comparisons. `--audit-online`
adds the current advisory check. A complete blinded agent study can be
required with `--paired-report`. Its two wheel digests must match the run.

The release gate checks for per-case evidence regressions in the common
default mode and separately runs the 0.04 retrieval comparison. The opt-in
passage and ranking arms provide separate comparison receipts. The timing lane
freezes per-operation p95 limits from baseline-only calibration before the
candidate samples. Each margin uses the greatest of 20% of baseline p95,
twice the baseline sample spread and 50 milliseconds. Baseline drift beyond
the frozen limit marks the comparison incomplete.

### Paired developer outcomes

[The paired Quarry fixture](developer/paired/) includes a lookup, a cross-source
diagnosis and a patch. Use independently installed baseline and candidate
wheels. The runner seeds identical Git workspaces from the frozen evidence
corpus, leaves each model turn its own workspace and Indexed profile, verifies
that the scoring rubric is unreadable inside the sandbox, and sends the same
prompt and tool budget in each arm. The ordinary arm gets the same files, Git
and issue capture without Indexed MCP. The default schedule counterbalances
ordinary versus released and released versus candidate across three repeats.
The model provider session must be available to execute this profile.

```bash
uv run python scripts/developer_eval_compare.py run \
  --out /tmp/indexed-paired --codex "$(command -v codex)" \
  --model gpt-6.2-sol --reasoning medium --hf-home ~/.cache/huggingface \
  --baseline-wheel /path/to/baseline.whl --baseline-indexed /path/to/baseline/bin/indexed \
  --candidate-wheel /path/to/candidate.whl --candidate-indexed /path/to/candidate/bin/indexed
```

Share `blind.json` and the task rubric with a reviewer. Keep `private/` out of
that review. Supply a JSON object keyed by opaque turn ID, with boolean
`correct` and `citation_supported` for lookup and diagnosis, and an empty
object for each patch. Patch acceptance is measured against the hidden test
in a restricted sandbox after the model turn ends. Then score the pairs.

```bash
uv run python scripts/developer_eval_compare.py score \
  --run /tmp/indexed-paired --labels /path/to/blind-labels.json --out /tmp/indexed-paired-score.json
```

The report keeps correctness, citation support, patch acceptance, elapsed time,
tool calls, provider token usage and actual Indexed calls distinct. A failed
provider session leaves a partial receipt and an incomplete status. Use `--case
lookup --repeats 1` for a diagnostic smoke.

## Notes

### Corpus pinning

Code and documentation bytes come from `git show <source_repo_rev>:<source>`.
The revision identifies the bytes actually read; it does not describe an
uncommitted working-tree copy. Sanitized GitHub extracts are separate local
snapshot inputs. Their entries record upstream URL, captured revision/time,
sanitization notes, input path and hash. They do not claim that transformed
text existed at the repository revision.

Per-file hashes and the sorted tree hash bind the corpus bytes.
The runner refuses extra files, directories, symlinks, ambiguous paths,
invalid artifact shapes, and mismatched corpus IDs before building.

`scripts/build_eval_corpus.py --check` verifies the pinned copies without
writing. Source edits, renames and deletion at a valid newer Git revision
are informational; corruption or missing pinned bytes fail. An invalid
`--rev` always fails. Rebuild deliberately with:

```bash
uv run python scripts/build_eval_corpus.py --rev <full-git-revision>
```

### Connector suite

`eval/connectors/` answers "is what a connector indexes findable?" for every type
in `CONNECTOR_REGISTRY`. The product's own readers run against mocked Jira,
Confluence, Outline, GitHub, Notion and Slack APIs (`indexed.eval.connector_wire`); only the HTTP
transport is replaced, and an unmocked request raises.

- A document is `=== <id> | <title>`, optional `@key value` lines, Markdown, then
  `--- comment <author>` blocks. Each API's own body format is rendered from it.
  In Slack a record is one thread and the comments are its replies.
- `scope` searches all nine collections at once, `solo` only the case's source.
- Tune on `dev`; `holdout` is for reporting.
- A new connector fails `test_every_registered_connector_is_judged` until it has
  a corpus and answerable and unanswerable cases in both splits.
- `tests/eval/test_connector_ranking.py` holds the engine to `report.json` within
  0.04. Replace the report with `--write-baseline` in the change that moves it.

Results and limits: [connector-suite report](../docs/spec/eval/connector-suite-2026-12-22.md).

### Judgments and metric definitions

The original 15 probes use public issue titles. Eight authored probes add
exact symbols, config keys, error identifiers, issue/PR numbers,
paraphrased implementation intent and rationale. Cases name relevant files,
similar distractors, provenance, rationale and `answered_by` anchors.

Anchor tests resolve `file:line`, `file:first-last` and comma-separated
references against the pinned files. They check document membership, line
range and nonblank endpoints. They do not determine whether the prose or
code supports the judgment. Review that relevance manually whenever fixtures
or judgments change. Freeze judgments before measuring.

- Document ranking keeps the first occurrence of each canonical file name.
  Ties preserve the engine's order.
- Hit-rate@k is the fraction of scored answerable cases with any relevant
  document in the first k results. Empty rankings count as misses.
- Reciprocal rank is 1 divided by the first relevant document's rank, or zero
  for a miss. MRR averages it over scored answerable cases; it is not cut at k.
- Unanswerable cases are outside those denominators. Distractor leakage counts
  unanswerable cases with a labeled distractor inside the first k results.
- Collection load errors and malformed retrieval envelopes are trusted-context
  failures. They are recorded separately and excluded from the denominators.
  A report containing them cannot become a baseline.

Saved query identities, judgments, ranks, arithmetic, counts and failure
summaries must agree before comparison. A report cannot improve by dropping
a query or changing only a headline metric.

### Reports and comparison

Reports record the corpus/case hashes, effective embedding/search/reranker
settings, model cache snapshots, Python/platform, dependency versions and code
provenance. Inspect these fields before attributing movement to ranking code.

A same-environment baseline test checks corpus, case and effective settings.
The historical baseline has a different generated-path policy; exact rankings
are skipped unless the policy also matches. Exact numeric/rank assertions apply only to matching numerical
environments. Different CPUs, Python/library builds or model snapshots can
change retrieval floats even when metric arithmetic is deterministic.

`compare` returns 0 for unchanged/improved, 1 for regressed, and 2 for invalid
or incomparable reports. Corpus, judgment or configuration changes are different
experiments. Tolerance must be finite and nonnegative.

A per-case rank drop, newly failed case, aggregate metric drop, or increased
unanswerable leakage counts as regression. A compensating improvement cannot
hide a regressed case. Recomputing metrics at a different k also recomputes
leakage at that cut.

Default versus reranked reports intentionally differ in configuration.
Present their side-by-side metrics and per-case movement as an experiment;
ordinary comparison must keep returning incomparable across configurations.

[`experiment.json`](experiment.json) holds the dense against dense-plus-rerank
experiment and its per-case rank movements. Some cases move down despite a higher
average MRR. This small experiment sets no tolerance or general superiority
claim. Both of its reports record the dirty working tree and exact source
fingerprint measured before the commit gate.

### CI gate

The `eval` job in `.github/workflows/ci.yml` measures the captured event base and its corresponding PR
merge result in one job. It fetches immutable SHAs, verifies both merge parents,
and verifies each measured HEAD. Each side uses its own detached worktree and
`uv sync --locked` environment. Dispatch measures its captured revision twice;
it never resolves a moving branch tip. The common launcher is captured once
from the merge result and runs by absolute path through each side's own Python.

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

One comparator validates complete saved reports with
`indexed.eval.report_validation.report_problems` before metrics or fingerprints.
Both sides require every selected metric, identical query identities/judgments,
full effective model/score configuration, selected model snapshots, complete
CPU/system/Python identities and matching common instrumentation. Invalid
containers, missing evidence, nonfinite/unrepresentable numbers and invalid
tolerance exit 2 with an invalid-result JSON and no verdict. Regressions exit 1;
valid within-policy measurements exit 0. The publisher consumes this sole verdict.

The retained policy is **0.04 absolute points** for hit-rate@k and MRR.
Distractor leakage remains report-only. The converter's relative input paths
keep generated absolute path prefixes from moving ranks. Bounded same-source
validation is not a universal determinism guarantee.

The committed `eval/baseline.json` remains a historical drift reference, with
its original physical-path context. Exact reproduction requires the same input
policy and numerical environment. CI compares its two fresh reports instead.
Machine-block adoption for legacy reports still requires matching the actual
job platform and never overwrites an explicit recorded machine block.

Both reports and `eval-ab.json` are uploaded. A failed harness blocks
measurement; the publisher still displays unavailable phases and preserves
failures. The publisher step alone is advisory. Fork/manual runs retain summary
and artifacts. Dispatch `variance_repeats` accepts integers 1 through 10.

After artifact upload, a Node 24 publisher writes the job summary and updates
one bot comment on same-repository pull requests. The comment shows the verdict,
both revisions, both fingerprints, the metric table and the per-case rank
movement, and links to the workflow run and its artifacts. Missing or malformed
`eval-ab.json` is shown as unavailable. A newer PR head prevents an older run
from updating the comment.

Fork pull requests and manual runs retain the job summary and artifacts, with
a notice explaining why no PR comment was posted. Comment publication failures
produce warnings. The publisher uses read-only repository contents and
job-scoped PR comment permission; it does not use `pull_request_target`.

Real missing/corrupt-collection tests use the
facade with a local MockEmbedding; mock scores prove failure plumbing, not
retrieval quality.

Gate identity validation requires a present model's nonempty selected snapshot
and weights. Active reranking also requires its model name and valid cache;
an absent inactive reranker remains compatible. Common instrumentation, when
present, must include a full revision, matching effective normalization policy,
and exactly two valid SHA256 digests for launcher and canonical helper.
CI passes `--require-common-harness`; ordinary local/legacy reports may omit
that instrumentation. Errored queries invalidate the gate rather than reducing
its metric denominators.

Measurement setup/base/head/repeat failures exit 2 through the shared error
trap. They do not synthesize a verdict artifact: the publisher shows the failed
measurement phase and unavailable verdict. Comparator input-read, host-adoption
and report-validation failures write an explicit invalid-result artifact.

The publisher validates comparator-invalid artifacts separately from pass/fail
artifacts. Early failures may contain label-only sides and null tolerance;
unknown identity fields render as unavailable, while escaped reasons retain the
invalid status. Pass/fail still requires complete machine/interpreter sides.
Invalid reasons are limited to ten displayed entries with bounded text and an
artifact link for omitted content; invalid artifacts show no gating table.

### Limits

The corpus remains small, flat and basename-identified. Nested corpora and
duplicate canonical file names are refused. Sanitized GitHub text proves local
fixture retrieval, not live connector behavior. Document-level relevance does
not establish that every returned chunk is sufficient evidence for an agent.

See the [root README](../README.md).
