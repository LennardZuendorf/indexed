---
type: decision
updated: 2026-12-26
---

# 2026-12-23: one change-aware CI workflow, Python 3.14 only

> The benchmark part is superseded 2026-12-26 by [comparing PRs with their base](benchmark-compare-base.md).

**Decision:** Support Python 3.14 only. One `ci.yml` with a required `ci` check,
a `weekly.yml` for slow checks, and Task commands shared with local runs. The
advisory benchmark, committed baseline and baseline guard, spec-root workflow,
Codecov, the size ratchet and the legacy spec-root script are removed. Spec and
code checks are separate jobs, and `vibe spec validate` is the spec check. See [CI](../tech/ci.md).
**Rationale:** the owner approved it. A check stays only if it can catch a product
defect that no other check catches. The four-version matrix ran one interpreter,
and the characterization tests ran in no workflow.
**Supersedes:** the external benchmark action (2026-07-11) and the baseline
refresh lane (2026-10-27).
