---
type: tech
updated: 2026-12-23
applies: [".github/workflows/**", Taskfile.yml, scripts/ci_changes.py]
---

# CI

`ci.yml` runs on PRs (drafts skipped; `ready_for_review` starts a run) and on
`main`. `weekly.yml` runs the OSV audit, the benchmarks and the end-to-end
smokes. `python-release-ci.yml` runs lint and tests before it builds; PyPI
trusted publishing is bound to that file name.

| Job | Command | Holds |
| --- | --- | --- |
| `changes` | `scripts/ci_changes.py detect` | which parts run |
| `lint` | `task lint`, `spec`, `audit` | ruff, ty, import graph; spec root; OSV |
| `test` | `task test` | unit (parallel) + integration (serial), coverage ≥85% over both |
| `e2e` | `task e2e` | the wheel installed in a venv, installer and OpenCode host smokes |
| `eval` | inline | [retrieval gate](retrieval-eval-gate/README.md), PR and manual only |
| `ci` | `scripts/ci_changes.py gate` | the one check to require |

`ci` fails on any failed or cancelled job, on a `changes` result other than
success, and on a skipped job that `changes` did not say to skip.

## Change detection

`scripts/ci_changes.py` holds the rules for CI and for `task check`. A rule names
what may be skipped, so a forgotten path costs time and never safety. No rule, an
empty or failed comparison and a manual run all select everything. A PR compares
the merge commit with its first parent, a push with the previous tip, and
`task check` compares the merge base with `origin/main` plus uncommitted and
untracked files.

- `docs/spec/`, `docs/superpowers/` and other prose run only the spec check. No
  test reads `docs/`.
- Skills, installers, hooks and the plugin manifest ship, so they count as code.
- `eval` runs for `core`, `eval`, `connectors`, `parsing` and its own harness.
- Build config, lockfiles, the workflow, the script and `conftest.py` run all.

## Interpreter

Python 3.14 only. `.python-version` outranks the interpreter a workflow sets up,
so `scripts/test.sh` asserts the version it runs on. The eval job sets
`UV_PYTHON` so that a base revision is measured on the same interpreter.

The tests fetch `all-MiniLM-L6-v2` first and pin `HF_HUB_CACHE` to an absolute
path, because tests isolate HOME. CI sets `INDEXED_REQUIRE_LIVE_MODEL=1`.
