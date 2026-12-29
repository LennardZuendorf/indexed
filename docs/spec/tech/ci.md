---
type: tech
updated: 2026-12-26
applies: [".github/workflows/**", Taskfile.yml, scripts/changes.py]
---

# CI

`ci.yml` runs on PRs (drafts skipped; `ready_for_review` starts a run) and on
`main`. `weekly.yml` runs the OSV audit, the benchmarks and the end-to-end
smokes. `python-release-ci.yml` runs lint and tests before it builds; PyPI
trusted publishing is bound to that file name.

Each name is a job and, unless marked inline, a Task command.

| Job | Command | Holds |
| --- | --- | --- |
| `changes` | `scripts/changes.py detect` | which parts run |
| `spec` | `task spec` | `vibe spec validate` (no Python; not `--strict` while warnings remain) |
| `lint` | `task lint` | ruff, ty, import graph, actionlint with a pinned shellcheck (it silently uses whichever is on PATH, so local and CI results differed) |
| `audit` | `task audit` | OSV, for dependency changes |
| `test` | `task test` | unit (parallel) + integration (serial), coverage ≥85% over both |
| `e2e` | `task e2e` | the wheel installed in a venv, installer and OpenCode host smokes |
| `eval` | inline | [retrieval gate](retrieval-eval-gate/README.md), PR and manual only |
| `bench` | inline | [speed against the PR base](ci-benchmarking/ci-benchmarking.md), PR and manual only |
| `ci` | `scripts/changes.py gate` | the one check to require |

`ci` fails on any failed or cancelled job, on a `changes` result other than
success, and on a skipped job that `changes` did not say to skip. It also reports
its result on the saved-results commit of `bench`, which skips CI.

## Change detection

`scripts/changes.py` holds the rules for CI and for `task check`. A rule names
what may be skipped, so a forgotten path costs time and never safety. No rule, an
empty or failed comparison and a manual run all select everything. A PR compares
the merge commit with its first parent, a push with the previous tip, and
`task check` compares the merge base with `origin/main` plus uncommitted and
untracked files.

- `spec` runs for `docs/spec/` and `docs/superpowers/`; it needs `vibe` or `vibe-spec`.
- Other prose runs nothing: no test reads it. The one exception is
  `features/project-init/product.md`, whose example a unit test parses.
- Skills, installers, hooks and the plugin manifest ship, so they count as code.
- `eval` runs for `core`, `eval`, `connectors`, `parsing` and its own harness.
- `bench` runs for `core`, `parsing`, `tests/benchmarks/` and what else the timed
  search executes; connectors only run in its setup. `task check` leaves it to CI
  and says so. Saved results under `.benchmarks/baselines/` run nothing.
- Build config, lockfiles, the CI workflow and the script run all. Shared test
  helpers run every code part.

## Interpreter

Python 3.14 only. `.python-version` outranks the interpreter a workflow sets up,
so `scripts/test.sh` asserts the version it runs on. In the eval and bench jobs uv
picks the measured Python, not `setup-python` or the action's `python-version`;
`UV_PYTHON` gives both revisions the same one.

The tests and the benchmark jobs fetch `all-MiniLM-L6-v2` first and pin an absolute
`HF_HUB_CACHE`, because tests isolate HOME. CI sets `INDEXED_REQUIRE_LIVE_MODEL=1`.
