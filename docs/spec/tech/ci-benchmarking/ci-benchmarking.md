---
type: tech
updated: 2026-12-26
applies: [.github/workflows/ci.yml, .github/workflows/weekly.yml, ".benchmarks/baselines/**", "tests/benchmarks/**"]
---

# Benchmarking

`pytest-bench-action` with `compare: base` measures two revisions back to back in
one job, each in its own worktree and locked environment, both on Python 3.14. It
compares the fastest round of `test_parse_markdown_docs`,
`test_parse_large_markdown` and `test_e2e_v2_search`.

| Run | Base | Head | Writes |
| --- | --- | --- | --- |
| `bench` in `ci.yml`, blocking | first parent of the merge commit | merge commit | saved results, on the PR branch |
| `benchmarks` in `weekly.yml` | last GitHub release | `main` | nothing: `contents: read` |

The base of the weekly run comes from the release, not from `git describe`: the
release tags are not in `main`'s history. Both use the action's rules:

- More than 20 % slower, or a removed benchmark, is a regression.
- Different hardware or Python, fewer than 3 rounds, a failed command or changed
  test data is **invalid**: no verdict, and the job fails.
- The PR label `benchmark-override` lets either pass. The report still says so.
  Push after setting it: a re-run keeps the labels of its original event.

The parsing corpus under `tests/benchmarks/fixtures/` is frozen and hash-locked. A
PR that changes it is invalid by design and needs the label; the weekly run stays
invalid until a release contains the new bytes.

## Saved results

The action commits the head's results to the PR as
`.benchmarks/baselines/<target branch>/<cpu>.json`, one file per CPU model, and
they merge with it. A later run on the same CPU model shows the drift against
them. That number comes from another run, so it never decides.

The commit is `[skip ci]`, sits on the tested commit and changes nothing else, so
`ci` reports its own result on it as a commit status. Remove `[skip ci]` from the
message when a squash merge lists that commit, or GitHub skips CI on `main` too.
