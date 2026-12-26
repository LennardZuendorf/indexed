# Knowledge-graph evaluation set

Stage 0 of [the knowledge graph](../../docs/spec/features/knowledge-graph/plan.md):
gold trails, "why" questions, the flat-search baseline and the thresholds, committed
before any link code. Thresholds do not change after results are seen.

| Path | Holds |
|---|---|
| `snapshot/items.jsonl` | 103 issues and 390 pull requests read by REST: title, body, comments |
| `snapshot/meta.json` | code revision, blob id and line count of every `src/indexed` Python file, counts |
| `gold.json` | 31 `file:line` trails with their stored blame result |
| `questions.json` | 40 "why" questions; the answer is an issue number |
| `thresholds.json` | gates G1 to G5, approved by the owner on 2026-12-24 |
| `baseline.json` | measured flat search over the snapshot, hybrid plus rerank |

The snapshot is text only, about 3.8 MB. The code is pinned by revision and blob id;
its bytes stay in git. Email addresses are replaced by `<email>`. Comments by bot
accounts are left out (`meta.json` counts them), so a live index holds more noise
than this one. PR review comments are not read, as the connector does not read them.

## Baseline

Flat search reaches the right issue in the top 5 for **28 of 40** questions (0.70).
G3 therefore needs at least 36 of 40. The search is the product default over the
GitHub collection only: hybrid, rerank on the top 10 chunks, so 9 questions got
fewer than 5 documents. On the same day, keeping the bot comments gave 26 of 40
and a rerank cut of 50 chunks gave 28 of 40; neither run is committed.

Dropping bot comments therefore makes this baseline stronger than the indexed
product, which reads them: 28 of 40 here against 26 of 40 with them.

## Labels

Every entry's `labelled_by` names an agent. **No person has checked them yet**; the
owner checks a sample before unit 7.

- `closes`: the Development panel of the PR's GitHub page (read 2026-12-24).
  `stated_in` says where the PR text also says it.
- `mentions`: a quote from the PR title or body, read by hand. The list is **not
  exhaustive**: before an extra `mentions` edge counts against G1, check it by hand.
- Commit and PR: `git blame` at the pinned revision, then the REST
  `commits/{sha}/pulls` answer for that commit.
- Gaps: `no_issue`, `direct_commit`, `stacked` (#495 inside #494) and `dirty` (apply
  `dirty_text` to the line without committing).
- Questions were written by an agent that had read the issues, in terms of what the
  code does. Some concern behaviour that the move to v2 only has since narrowed.
- Some questions echo the words of the issue title. That favours flat search.

## Reproduce

```bash
uv run python -m indexed.eval.links --out eval/links/baseline.json
```

No network is used apart from a first download of the two models. Do not rerun
`scripts/capture_links_snapshot.py` without `--graphql`: it replaces the data that the
labels and the baseline rest on. The owner runs the `--graphql` capture, with a token,
before unit 7.
