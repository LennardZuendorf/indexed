# Exact-query evaluation for Indexed #463

The independently labeled release-v1 set has 80 probes. Each of the four literal classes has 12 answerable and eight unanswerable probes. Smoke-v2 has 16 cases and control-v2 has five. The scopes, immutable source IDs, anchor digests, distractors, source bytes, model revisions and adjudication rules are recorded in `cases.json` and `freeze.json`. Smoke-v2 corrects the Jira own-key fixture and the same-source symbol decoy boundary. The release-v1 labels and source bytes were unchanged.

The original 24-query prototype is unreproduced. Its pinned corpus, complete queries and labels, model revision and dotted-token settings were unavailable locally. Compare the product against the untreated release-v1 cohort at relevance .45. Require nondecreasing document and passage hit@1, hit@5 and MRR@5 within every class, strict improvement in pooled document hit@1, zero newly admitted false positives, zero scope violations and passing rank sentinels. Reserve release and smoke judgments for evaluation. Changes informed by release judgments need a new independently labeled holdout before promotion.

The same-machine warm engine p95 limit for the frozen smoke/control scope is **428.86 ms**. Two untreated hybrid repeats over its 21 cases measured p95 values of 408.436 ms and 408.107 ms. The limit adds 5% to the slower repeat. This allowance leaves room for run-to-run variance while bounding regression on this fixture. Use the same offline snapshots, fixture, instrumentation and warm repeat count for this comparison. The separate large-corpus and end-to-end CLI/stdio latency comparisons need their own paired untreated measurements.

Run from the project root using an isolated Hugging Face cache containing the pinned snapshots.

```sh
HF_HOME=/path/to/fixture-model-cache HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
  uv run python scripts/measure_exact_queries.py --out /tmp/indexed-exact-report.json
```

For fresh-process timing, first prepare a scratch store with `--prepare-stores`, using the same `--fixture` and `--case` or `--study` selectors. In a separate process, pass the saved path as `--stores`, one case and arm, and `--warm-repeats 0`. Time the whole invocation for process startup plus search. The report separately captures the first engine call. Temporary default stores are created and cleaned automatically.
