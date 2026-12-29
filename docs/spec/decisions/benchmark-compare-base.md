---
type: decision
updated: 2026-12-26
---

# 2026-12-26: PRs are benchmarked against their base, by pytest-bench-action

**Decision:** Speed-relevant PRs run a blocking `bench` job that uses
`pytest-bench-action` with `compare: base`: base and merge result measured in one
job. The weekly run uses the same action against the last release. Results are
saved again under `.benchmarks/baselines/`, one file per CPU model, for
information only. `scripts/benchmark_release.sh`, `task bench` and the benchmark
half of `scripts/benchmark_ab.py` are removed. See
[Benchmarking](../tech/ci-benchmarking/ci-benchmarking.md).
**Rationale:** the owner approved it. The action was dropped because it judged a
PR against numbers from another run, while hosted runners change CPU model. It
now measures both sides itself, so the copy of that logic here is not needed.

**Bot commits and `contents: write` are accepted again.** Both reasons against them
are gone. A PR could write the numbers it was judged by; saved results no longer
decide anything. The bot commit was an untested head; it now sits on the tested
commit, holds only saved results, and `ci` reports its own result on it. Only a run
cancelled after the push leaves it without one, and a re-run repairs that.

**Supersedes:**

- the benchmark part of [the CI overhaul](ci-overhaul.md) (2026-12-23): weekly only,
  no saved results.
- from [the refresh PR decision](benchmark-baseline-refresh-pr.md) (2026-10-27): the
  read-only benchmark job and a baseline that moves only through its own PR.
