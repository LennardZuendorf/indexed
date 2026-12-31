---
type: tech
updated: 2026-12-31
applies: [.github/workflows/ci.yml, .github/workflows/weekly.yml, ".benchmarks/baselines/**", "tests/benchmarks/**"]
---

# Benchmarking

`pytest-bench-action` with `compare: base` measures two revisions back to back in
one job, each in its own worktree and locked environment, both on Python 3.14. It
compares fastest rounds for `test_parse_markdown_docs`, `test_parse_large_markdown`,
`test_e2e_v2_search` and `test_graph_` cases. The latter build, update, open and
query a fixed Python and Markdown graph. Cold opens exclude CLI startup.
A multilingual build exercises every Tree-sitter suffix with 110 source files.
A second build covers 100 script, component, namespace and stylesheet files.
A separate 2,000-ticket chain measures a ten-node overview with bare Jira keys.

| Run | Base | Head | Writes |
| --- | --- | --- | --- |
| `bench` in `ci.yml`, blocking | first parent of the merge commit | merge commit | saved results, on the PR branch |
| `bench` on a manual run | tip of the default branch | the chosen branch | nothing |
| `benchmarks` in `weekly.yml` | last GitHub release | `main` | nothing: `contents: read` |

A manual run needs a named base: the parent of a branch's last commit leaves out
its earlier commits. A branch behind `main` is then also measured against what it
lacks. The weekly base comes from the release, not from `git describe`: the release
tags are not in `main`'s history. All runs use the action's rules:

- More than 20 % slower, or a removed benchmark, is a regression. The action
  measures both sides a second time before it reports a slowdown.
- A new benchmark passes. The tests are selected with `-k`, because pytest fails on
  a node id that the base does not have.
- Different hardware or Python, fewer than 3 rounds, a failed command or changed
  test data is **invalid**: no verdict, and the job fails.
- The PR label `benchmark-override` lets either pass. The report still says so.
  Push after setting it: a re-run keeps the labels of its original event.

The parsing corpus under `tests/benchmarks/fixtures/` is frozen and hash-locked. A
PR that changes it is invalid by design and needs the label; the weekly run stays
invalid until a release contains the new bytes.

Known limit: `test_e2e_v2_search` indexes each side's own `README.md` and
`docs/index.md`, which the test-data check does not cover.

## Saved results

The action commits the head's results to the PR as
`.benchmarks/baselines/<target branch>/<cpu>.json`, one file per CPU model, and
they merge with it. A later run on the same CPU model shows the drift against
them. That number comes from another run, so it never decides.

A PR updates its file when a benchmark is new or gone, or moved more than 40 %
(`update-tolerance`). Of 14 pairs of runs on the same CPU model in the old baseline
history, 11 differed by more than 5 % and one by more than 40 %, so a lower limit
would commit noise to nearly every PR.

The commit is `[skip ci]`, sits on the tested commit and changes nothing else, so
`ci` reports its own result on it as a commit status. A run cancelled after the push
leaves that commit without one: re-run it.

The repository's default squash message must be the PR title only. With the commit
messages in it, `[skip ci]` reaches `main` and GitHub skips CI there.
