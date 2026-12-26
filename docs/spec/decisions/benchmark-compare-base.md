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
now measures both sides itself, so the copy of that logic here is not needed. The
`[skip ci]` commit that carries saved results gets the result of the commit it
sits on, so the PR head is never without a `ci` result.
**Supersedes:** the benchmark part of [the CI overhaul](ci-overhaul.md)
(2026-12-23): weekly only, no saved results.
