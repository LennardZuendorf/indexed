# eval/m2

The held-out mixed corpus: one project scope, three source types, 27 frozen
judgments. It is for anyone measuring M2 "Measured ranking"
(`docs/spec/concepts/readiness/m2-merged-project-search.md`) on four variants: dense, dense+rerank, hybrid and hybrid+rerank.

## Run

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run python scripts/measure_m2_baseline.py --out eval/m2/report.json
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 uv run python scripts/measure_m2_ranking.py --out eval/m2/ranking-report.json
uv run pytest tests/eval -q
```

## Layout

| Path | Purpose |
|---|---|
| `corpus/issues/*.json` | Eight recorded GitHub issue fixtures (REST issue + comments shape), served by a fixture reader and chunked by the real `GitHubDocumentConverter`. |
| `corpus/wiki/**/*.md` | Eight Markdown wiki pages: architecture, runbooks, concepts, guides and one ADR. |
| `corpus/code/**/*.py` | Eight source files from the same fictional `acme/orbit` project. |
| `corpus.json` | Per-file SHA-256, byte count, source type, document id, and the tree hash. |
| `cases.json` | 27 cases: query, source, relevant document ids, distractors, kind, exact-identifier flag, provenance, rationale, anchor; plus `k` and the abstention floor. |
| `report.json` | The frozen dense and dense+rerank baseline, from `scripts/measure_m2_baseline.py`. |
| `ranking-report.json` | The report over all four variants, from `scripts/measure_m2_ranking.py`. |

`acme/orbit` is fictional. The issue files are sanitized recordings in the
GitHub REST shape, committed so no test ever calls the GitHub API; they are not
live responses and the manifest says so. Wiki and code files are authored for
this set. The prose is internally consistent with the code, which is what makes
a relevance judgment arguable.

## Notes

### Checksums

`corpus.json` is the identity: `load_mixed_corpus` refuses a file the manifest
does not pin, a missing file, and any byte that no longer matches its hash. The
tree hash is SHA-256 over sorted `"<sha256>  <path>\n"` lines. There is no
automatic writer on purpose — editing a fixture means recomputing its `sha256`,
`bytes` and the tree hash by hand and reviewing that diff. The committed tree
hash is recorded in `docs/spec/eval/m2-baseline.md`.

### Judgments

- Every case names the source that owns the answer. A document listed in
  `relevant` must be the corpus `doc_id` (`acme/orbit#142`,
  `wiki/runbooks/…`, `code/orbit/…`), never a fixture path.
- Unanswerable cases have an empty `relevant` list and at least one distractor.
  They are never folded into hit-rate or MRR; they are scored only on whether a
  candidate clears the abstention floor (a leak).
- Nine cases are exact-identifier probes (`--fail-on-empty`, `sync.batch_size`,
  `_rrf_fuse`, `ManifestError`, `RetryBudget`, `hit_rate`, issue numbers, field
  names). The rest are semantic paraphrases.

### Abstention floor

`cases.json` pins `abstention_floor` (currently 0.60 unified relevance). It was
frozen before the variant comparison and applies to every case: a document
below it is not reported as an answer. It is a policy cost as well as a
protection — three dense code answers fall below it — and the report shows that
rather than hiding it.

See the [evaluation harness](../README.md).
