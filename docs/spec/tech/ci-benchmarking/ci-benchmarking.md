---
type: tech
updated: 2026-12-23
applies: [scripts/benchmark_release.sh, scripts/benchmark_ab.py, "tests/benchmarks/**"]
---

# Benchmarking

`task bench` (`scripts/benchmark_release.sh`) measures the last release tag and
HEAD back to back on one machine, each in its own worktree and locked
environment, both on Python 3.14. `weekly.yml` runs it. No PR waits for it and no
baseline is committed: a number carries the machine that produced it.

The parsing corpus under `tests/benchmarks/fixtures/` is frozen and hash-locked.
Changing it makes the comparison invalid until a release contains the new bytes.
