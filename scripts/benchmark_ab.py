#!/usr/bin/env python3
"""Same-job A/B comparator for the PR benchmark and retrieval gates.

Reads two measurement files taken back to back on one runner — the captured event base
and corresponding PR merge result — and turns their ratio into the gate's
only verdict. No committed baseline is read here: a cross-run number carries the
machine that produced it, so it can report drift but cannot decide a PR
(docs/spec/tech/ci-benchmarking/README.md).

Two shapes are accepted, because both gates answer the same question:

* **pytest-benchmark results** (``benchmarks``) — seconds, lower is better, and
  the tolerance is a percentage of the captured base.
* **``indexed.eval.report.v1``** retrieval reports — hit-rate@k and MRR, higher
  is better, and the tolerance is an absolute metric delta.

Two failure modes are kept apart on purpose:

* **a regression** — the head is worse than its own captured base past tolerance.
  That is a verdict, and the gate fails.
* **an invalid measurement** — the two files disagree on machine fingerprint,
  interpreter, corpus tree, case set or retrieval configuration, so the
  comparison measures the harness rather than the diff. That is a bug to fix,
  not a verdict to record, so it exits with its own code and message.

A retrieval configuration change is the one case where the two sides of the A/B
are not two revisions. If the diff changes the configuration, comparing the base
revision with the head measures two eras, not the switch, so the run must supply
a third report: the **head's own code** measured under the captured base
configuration (``--head-base-config``). The verdict is then the head's code
under the base configuration against the head's code under the proposed one —
same binary, same corpus, same machine, only the switch moved. Without that
third measurement a configuration change is refused, naming what is missing.
See docs/spec/tech/retrieval-eval-gate/retrieval-eval-comparator.md.

The benchmark lane is refused too when a result file cannot say what it
measured: every benchmark must report at least :data:`MIN_ROUNDS` repeats, and
both files must carry the job-stamped fixture-set identity (``--stamp-corpus``,
see :func:`corpus_identity`). One round is the runner's mood rather than the
diff, and a comparison over an unnamed corpus measures nothing — an absent
identity is a refusal, never a pass.

Usage::

    python scripts/benchmark_ab.py --base base.json --head head.json \\
        --tolerance 20 --summary "$GITHUB_STEP_SUMMARY"

    python scripts/benchmark_ab.py --base base.json --head head.json \\
        --tolerance 0.04 --out eval-ab.json

    python scripts/benchmark_ab.py --spread run1.json run2.json run3.json

Exit codes: 0 pass, 1 regression, 2 measurement invalid (or unusable input).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

PASS_EXIT = 0
REGRESSION_EXIT = 1
INVALID_EXIT = 2

BENCHMARK_SHAPE = "pytest-benchmark"
EVAL_SHAPE = "indexed-eval"

#: Repeats a benchmark row needs before it may decide anything. pytest-benchmark
#: records the achieved count per row; a single round is the runner's mood, not
#: the diff, so a file carrying fewer is refused rather than compared.
MIN_ROUNDS = 3

#: Top-level key the measuring job stamps into its own pytest-benchmark JSON.
CORPUS_KEY = "benchmark_corpus"

#: Fixture set the A/B benchmarks read, relative to the measured tree. Each side
#: digests its own copy, so a PR that changes the corpus cannot be compared.
DEFAULT_CORPUS_ROOT = Path(__file__).resolve().parents[1] / Path(
    "tests/benchmarks/fixtures"
)

#: Retained approved absolute-point policy. Historical CI boundary movement
#: was 0.0307 MRR (run 41422911438); that did not diagnose its cause. A later
#: controlled local experiment isolated generated absolute path context, fixed
#: only inside evaluation. Keep 0.04; bounded same-source validation is not a
#: universal determinism bound or authority to widen this policy.
EVAL_TOLERANCE = 0.04

#: Retrieval metrics the gate decides on. Leaks stay report-only (issue #204).
EVAL_GATE_METRICS = ("hit_rate", "mrr")

#: Direction of each retrieval metric: higher is better, leaks are lower.
EVAL_METRIC_DIRECTION = {
    "hit_rate": True,
    "hit_rate_at_5": True,
    "mrr": True,
    "unanswerable_distractor_leaks": False,
}


class MeasurementInvalid(Exception):
    """The two result files cannot be compared; there is no verdict to give."""


@dataclass
class Row:
    """One measurement, as taken on both sides of the A/B."""

    name: str
    base: float
    head: float
    higher_is_better: bool = False
    gating: bool = True

    @property
    def delta(self) -> float:
        """Head minus base, in the metric's own unit."""
        return self.head - self.base

    @property
    def change_pct(self) -> float:
        """Relative change; positive is slower for a duration benchmark."""
        return (self.head - self.base) / self.base * 100.0

    def worse_by(self, unit: str) -> float:
        """How far the head moved the wrong way, in the tolerance's unit."""
        if unit == "points":
            return -self.delta if self.higher_is_better else self.delta
        return self.change_pct


@dataclass
class Result:
    """Everything the caller needs to print, summarise and exit on."""

    rows: list[Row] = field(default_factory=list)
    regressions: list[Row] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    cases: list[dict[str, Any]] = field(default_factory=list)
    shape: str = BENCHMARK_SHAPE
    stat: str = "min"
    unit: str = "pct"
    #: What the two sides are: two revisions, or one revision under two
    #: configurations. Named so the verdict cannot hide which experiment ran.
    comparison: str = "revisions"
    #: ``key -> [before, after]`` for the configuration this diff moved.
    config_changes: dict[str, list[Any]] = field(default_factory=dict)

    @property
    def gating_rows(self) -> list[Row]:
        return [row for row in self.rows if row.gating]

    def decide(self, tolerance: float) -> None:
        """Split the gating rows into within-tolerance and over-tolerance."""
        self.regressions = [
            row for row in self.gating_rows if row.worse_by(self.unit) > tolerance
        ]


def shape(doc: dict) -> str:
    """Which gate produced this file."""
    doc = object_value(doc, "report")
    if str(doc.get("schema", "")).startswith("indexed.eval.report"):
        return EVAL_SHAPE
    if isinstance(doc.get("benchmarks"), list):
        return BENCHMARK_SHAPE
    raise MeasurementInvalid(
        "one of the two files is neither a pytest-benchmark result nor an "
        "indexed eval report, so there is nothing to compare."
    )


def _machine(doc: dict) -> dict:
    """Machine block of either shape, in pytest-benchmark's layout.

    Retrieval reports record the same block under ``environment.machine`` so one
    fingerprint function serves both gates.
    """
    doc = object_value(doc, "report")
    info = doc.get("machine_info")
    if isinstance(info, dict):
        return info
    environment = doc.get("environment")
    if isinstance(environment, dict) and isinstance(environment.get("machine"), dict):
        return environment["machine"]
    return {}


def fingerprint(doc: dict) -> str:
    """Require the full CPU/system identity before using it."""
    info = object_value(_machine(object_value(doc, "result")), "machine")
    cpu = object_value(info.get("cpu"), "machine.cpu")
    brand = text_value(cpu.get("brand_raw"), "cpu.brand_raw")
    arch = text_value(cpu.get("arch"), "cpu.arch")
    count = cpu.get("count")
    if type(count) is not int or count <= 0:
        raise MeasurementInvalid("cpu.count must be a positive integer.")
    system = text_value(info.get("system"), "machine.system")
    return f"{brand}|{arch}|{count}|{system}"


def interpreter(doc: dict) -> str:
    """Require the producing Python identity."""
    if shape(doc) == BENCHMARK_SHAPE:
        return text_value(
            _machine(doc).get("python_version"), "machine_info.python_version"
        )
    return text_value(
        object_value(doc.get("environment"), "environment").get("python"),
        "environment.python",
    )


def host_fingerprint() -> str:
    """Fingerprint of the machine running this process, in the report's shape.

    The job that measures both sides knows its own machine; printing that once
    (and validating any recorded ``environment.machine`` against it) is how the
    gate proves both measurements ran here rather than merely asserting it.
    """
    brand = ""
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("model name"):
                brand = line.split(":", 1)[1].strip()
                break
    except (OSError, IndexError):
        pass
    brand = brand or platform.processor() or "?"
    return "|".join([brand, platform.machine(), str(os.cpu_count()), platform.system()])


def adopt_host_machine(doc: dict, host: str) -> str | None:
    """Stamp this job's machine into a report that predates the machine block.

    Reports written before ``environment.machine`` existed (any captured base from
    a commit older than this feature) cannot name their own host. The job can:
    it measured this side on this runner minutes ago. Adoption is not a free
    pass — it happens only when the report's recorded ``platform`` string is
    the running machine's, which a report copied from another host fails. An
    explicit machine block is never overwritten; a disagreement is invalid.
    """
    if _machine(doc) or not host:
        return None
    parts = host.split("|")
    if len(parts) != 4:
        raise MeasurementInvalid(
            f"the job fingerprint {host!r} is not brand|arch|count|system."
        )
    brand, arch, count, system = parts
    environment = object_value(doc.get("environment"), "environment")
    recorded = environment.get("platform")
    current = platform.platform()
    if recorded != current:
        raise MeasurementInvalid(
            f"a report has no machine block and its platform {recorded!r} is not "
            f"this job's {current!r}. Same-job measurement invalid — that "
            "report was not produced on this machine."
        )
    try:
        cpu_count = int(count)
    except ValueError as exc:
        raise MeasurementInvalid(
            f"the job fingerprint {host!r} carries a non-integer core count."
        ) from exc
    doc.setdefault("environment", {})["machine"] = {
        "cpu": {"brand_raw": brand, "arch": arch, "count": cpu_count},
        "system": system,
    }
    return (
        f"a report predates environment.machine; adopted this job's "
        f"fingerprint {host} after its platform string matched this machine."
    )


def _check_same_machine(
    base_doc: dict,
    head_doc: dict,
    host: str | None = None,
    *,
    also: dict | None = None,
) -> None:
    """Refuse to turn a machine mismatch into a verdict: that is a harness bug.

    ``also`` is the second head measurement of a configuration A/B. It ran in
    the same job, so it has to name the same runner and interpreter as the
    other two; a third machine is the same harness bug as a second one.
    """
    sides = [("head", head_doc)]
    if also is not None:
        sides.append(("base-configuration measurement", also))
    was = fingerprint(base_doc)
    if host:
        for side, doc in [("captured base", base_doc), *sides]:
            if _machine(doc) and fingerprint(doc) != host:
                raise MeasurementInvalid(
                    f"the {side} report records {fingerprint(doc)}, but this job runs on "
                    f"{host}. Same-job measurement invalid — one side was "
                    "measured somewhere else, so the ratio is not a verdict."
                )
    base_py = interpreter(base_doc)
    for side, doc in sides:
        now = fingerprint(doc)
        if now != was:
            raise MeasurementInvalid(
                f"the captured base was measured on {was}, the {side} on {now}. "
                "Same-job measurement invalid — this is a harness bug, not a verdict."
            )
        side_py = interpreter(doc)
        if side_py != base_py:
            raise MeasurementInvalid(
                f"the captured base was measured with Python {base_py}, the {side} "
                f"with Python {side_py}. Same-job measurement invalid — numbers from "
                "different interpreters are not comparable."
            )


def object_value(value: object, label: str) -> dict:
    """Require a JSON object before reading its fields."""
    if not isinstance(value, dict):
        raise MeasurementInvalid(f"{label} must be an object.")
    return value


def text_value(value: object, label: str) -> str:
    """Missing identities cannot establish a comparable experiment."""
    if not isinstance(value, str) or not value.strip():
        raise MeasurementInvalid(f"{label} must be a nonempty string.")
    return value


def benchmark_name(value: object) -> str:
    """pytest-benchmark fullnames can omit the common tests/ prefix."""
    return text_value(value, "benchmark fullname").removeprefix("tests/")


def corpus_identity(root: Path) -> dict[str, Any]:
    """Identity of the frozen fixture set a benchmark run measured.

    The digest names every file by relative path and content, so a run over a
    different corpus cannot be compared as if only the diff moved. The job that
    produced the numbers stamps this into its own result file; the comparator
    only requires that both sides agree on it.
    """
    entries = sorted(
        (
            path.relative_to(root).as_posix(),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in root.rglob("*")
        if path.is_file()
    )
    if not entries:
        raise MeasurementInvalid(
            f"the benchmark corpus {root} contains no files, so a run over it "
            "cannot name what it measured."
        )
    digest = hashlib.sha256()
    for relative, content in entries:
        digest.update(f"{relative}\0{content}\n".encode())
    return {"files": len(entries), "sha256": digest.hexdigest()}


def recorded_corpus(doc: dict, side: str) -> dict[str, Any]:
    """Require the identity the measuring job stamped into its result file."""
    identity = doc.get(CORPUS_KEY)
    if identity is None:
        raise MeasurementInvalid(
            f"the {side} benchmark result carries no {CORPUS_KEY} identity, so "
            "the corpus it measured is unknown. Same-job measurement invalid — "
            "a comparison over an unnamed corpus measures nothing."
        )
    identity = object_value(identity, f"the {side} {CORPUS_KEY}")
    files = identity.get("files")
    if type(files) is not int or files <= 0:
        raise MeasurementInvalid(
            f"the {side} {CORPUS_KEY}.files must be a positive integer."
        )
    return {
        "files": files,
        "sha256": _hash_identity(identity.get("sha256"), 64, f"{CORPUS_KEY}.sha256"),
    }


def _check_same_benchmark_corpus(base_doc: dict, head_doc: dict) -> None:
    """Refuse to compare two runs over different fixture sets."""
    was = recorded_corpus(base_doc, "captured base")
    now = recorded_corpus(head_doc, "head")
    if was != now:
        raise MeasurementInvalid(
            f"the captured base measured corpus {was['sha256'][:12]} "
            f"({was['files']} files), the head {now['sha256'][:12]} "
            f"({now['files']} files). Same-job measurement invalid — a corpus "
            "change is a different experiment, not a verdict on this diff."
        )


def samples(doc: dict, stat: str = "min", side: str = "result") -> dict[str, float]:
    """Require unique complete rows and finite positive selected durations."""
    benchmarks = object_value(doc, "result").get("benchmarks")
    if not isinstance(benchmarks, list) or not benchmarks:
        raise MeasurementInvalid("benchmarks must be a nonempty list.")
    out: dict[str, float] = {}
    for bench in benchmarks:
        bench = object_value(bench, "benchmark")
        name = benchmark_name(bench.get("fullname"))
        if name in out:
            raise MeasurementInvalid(f"duplicate benchmark fullname: {name}.")
        stats = object_value(bench.get("stats"), f"{name} stats")
        rounds = stats.get("rounds")
        if type(rounds) is not int or rounds < MIN_ROUNDS:
            counted = (
                f"{rounds} round{'' if rounds == 1 else 's'}"
                if type(rounds) is int
                else "no usable round count"
            )
            raise MeasurementInvalid(
                f"the {side} reports {counted} for {name}; the gate needs at least "
                f"{MIN_ROUNDS} repeats to separate this diff from the runner. "
                "Same-job measurement invalid."
            )
        value = stats.get(stat)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise MeasurementInvalid(f"{name} {stat} must be a numeric duration.")
        try:
            valid = math.isfinite(value) and value > 0
        except OverflowError:
            valid = False
        if not valid:
            raise MeasurementInvalid(
                f"{name} {stat} must be a finite positive duration."
            )
        out[name] = float(value)
    return out


def _benchmark_result(
    base_doc: dict,
    head_doc: dict,
    stat: str,
    expected_benchmarks: Iterable[str] | None = None,
) -> Result:
    """Require the identical selected benchmark set on both sides."""
    base_rows = samples(base_doc, stat, "captured base")
    head_rows = samples(head_doc, stat, "head")
    if base_rows.keys() != head_rows.keys():
        raise MeasurementInvalid(
            "base and merge result must contain identical benchmark sets."
        )
    expected = {benchmark_name(name) for name in expected_benchmarks or ()}
    missing = expected - base_rows.keys()
    if missing:
        raise MeasurementInvalid(
            f"selected benchmarks were not measured: {', '.join(sorted(missing))}."
        )
    result = Result(shape=BENCHMARK_SHAPE, unit="pct", stat=stat)
    for name in sorted(base_rows):
        row = Row(name, base_rows[name], head_rows[name])
        if not math.isfinite(row.change_pct):
            raise MeasurementInvalid(f"{name} ratio is not finite.")
        result.rows.append(row)
    return result


def _gate_numbers(value: object) -> None:
    """The gate must represent every numeric measurement without overflow."""
    if isinstance(value, dict):
        for item in value.values():
            _gate_numbers(item)
    elif isinstance(value, list):
        for item in value:
            _gate_numbers(item)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise MeasurementInvalid(
                "gate report numbers must be finite and representable."
            )


def _eval_config(report: dict) -> dict:
    """Every effective model/scoring/normalization setting defines the experiment."""
    return report["config"]


def _cache_identity(report: dict, name: str, *, required: bool) -> tuple | None:
    """Validate model-cache evidence before reading or comparing its identity."""
    environment = report["environment"]
    if name not in environment and not required:
        return None
    cache = object_value(environment.get(name), name)
    text_value(cache.get("cache_dir"), f"{name}.cache_dir")
    present, weights, snapshot = (
        cache.get("present"),
        cache.get("weights"),
        cache.get("selected_snapshot"),
    )
    if (
        type(present) is not bool
        or not isinstance(weights, list)
        or any(not isinstance(item, str) or not item.strip() for item in weights)
    ):
        raise MeasurementInvalid(
            f"{name} must record boolean present and a string weights list."
        )
    if len(weights) != len(set(weights)):
        raise MeasurementInvalid(f"{name} weights must be unique.")
    if present:
        text_value(snapshot, f"{name}.selected_snapshot")
        if not weights:
            raise MeasurementInvalid(f"{name} present model must name usable weights.")
    elif weights or snapshot is not None or required:
        raise MeasurementInvalid(
            f"{name} cache state does not identify the required model."
        )
    return (present, tuple(weights), snapshot) if required else None


def _hash_identity(value: object, length: int, label: str) -> str:
    """Equal omissions and malformed digest strings do not establish identity."""
    value = text_value(value, label)
    if re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is None:
        raise MeasurementInvalid(
            f"{label} must be a {length}-character lowercase hexadecimal identity."
        )
    return value


def _harness_identity(report: dict, *, required: bool) -> tuple | None:
    """Local legacy reports may omit instrumentation; CI may require it."""
    environment = report["environment"]
    if "common_harness" not in environment and not required:
        return None
    harness = object_value(environment.get("common_harness"), "common_harness")
    revision = _hash_identity(harness.get("revision"), 40, "common_harness.revision")
    policy = text_value(harness.get("policy"), "common_harness.policy")
    if policy != report["config"].get("input_context_policy"):
        raise MeasurementInvalid(
            "common_harness policy must match effective input_context_policy."
        )
    hashes = object_value(harness.get("files_sha256"), "common_harness.files_sha256")
    if set(hashes) != {"launcher", "canonical_helper"}:
        raise MeasurementInvalid(
            "common_harness files must identify exactly launcher and canonical_helper."
        )
    digests = tuple(
        _hash_identity(hashes[key], 64, f"common_harness.{key}")
        for key in ("launcher", "canonical_helper")
    )
    return revision, policy, digests


def _check_same_experiment(base_doc: dict, head_doc: dict) -> None:
    """Refuse to compare two different experiments: only the diff may differ.

    A corpus or case-set change is a different measurement, not a better or
    worse one. Calling it a regression (or a pass) would be the same class of
    lie as comparing two machines. The retrieval configuration is deliberately
    *not* checked here: it selects the comparison instead
    (:func:`configuration_changes`), because a configuration change is judged
    by the same code under both configurations.
    """
    base_corpus = (base_doc.get("corpus") or {}).get("tree_sha256")
    head_corpus = (head_doc.get("corpus") or {}).get("tree_sha256")
    if base_corpus != head_corpus:
        raise MeasurementInvalid(
            f"the pinned corpus differs ({str(base_corpus)[:12]} -> "
            f"{str(head_corpus)[:12]}). Same-job measurement invalid — a corpus "
            "change is a different experiment, not a verdict on this diff."
        )
    base_cases = (base_doc.get("case_set") or {}).get("sha256")
    head_cases = (head_doc.get("case_set") or {}).get("sha256")
    if base_cases != head_cases:
        raise MeasurementInvalid(
            f"the pinned case set differs ({str(base_cases)[:12]} -> "
            f"{str(head_cases)[:12]}). Same-job measurement invalid — a case-set "
            "change is a different experiment, not a verdict on this diff."
        )
    identity_keys = (
        "id",
        "query",
        "relevant",
        "distractors",
        "provenance",
        "rationale",
        "answered_by",
    )

    def identities(doc):
        return {
            record["id"]: {key: record.get(key) for key in identity_keys}
            for record in doc["queries"]
        }

    if identities(base_doc) != identities(head_doc):
        raise MeasurementInvalid("query identities or immutable judgments differ.")
    if not base_doc["queries"] or not head_doc["queries"]:
        raise MeasurementInvalid("evaluation reports must contain query evidence.")


def configuration_changes(base_doc: dict, head_doc: dict) -> dict[str, list[Any]]:
    """The effective settings two reports disagree on, as ``key -> [before, after]``.

    This is the selector for the comparison itself: an empty mapping means the
    diff did not touch the experiment, so two revisions are comparable; anything
    else means the configuration *is* the diff and only a same-code A/B can
    judge it.
    """
    base_config, head_config = _eval_config(base_doc), _eval_config(head_doc)
    return {
        key: [base_config.get(key), head_config.get(key)]
        for key in sorted(set(base_config) | set(head_config))
        if base_config.get(key) != head_config.get(key)
    }


def describe_configuration(changes: dict[str, list[Any]]) -> str:
    """``key 'before' -> 'after'`` pairs, for a message that names what moved."""
    return ", ".join(
        f"{key} {before!r} -> {after!r}" for key, (before, after) in changes.items()
    )


def _revision(report: dict) -> str:
    """The revision a report says it measured; a configuration A/B needs it."""
    return text_value(
        (report.get("environment") or {}).get("indexed_git_rev"),
        "environment.indexed_git_rev",
    )


def _check_configuration_ab(
    base_doc: dict,
    previous_doc: dict,
    head_doc: dict,
    changed: dict[str, list[Any]],
) -> dict[str, list[Any]]:
    """Require the second head measurement to be the same code, one switch apart.

    Three things have to hold, and each is a refusal rather than a verdict:

    * it is the **head's** revision — measuring an older revision under the
      previous configuration is the comparison this gate exists to prevent;
    * the two head runs move exactly the configuration the diff moves — no
      extra knob, so the delta is the switch and nothing else;
    * wherever the captured base names a changed setting, the second head run
      holds the base's value, so "the previous configuration" is the previous
      configuration and not a third one.
    """
    head_revision, previous_revision = _revision(head_doc), _revision(previous_doc)
    if previous_revision != head_revision:
        raise MeasurementInvalid(
            f"the second head measurement was taken at {previous_revision!r}, the "
            f"head at {head_revision!r}. A configuration change is judged on the same "
            "code under both configurations, never across revisions — measuring "
            "another revision under the previous configuration is the comparison "
            "this gate exists to prevent."
        )
    moved = configuration_changes(previous_doc, head_doc)
    if not moved:
        raise MeasurementInvalid(
            "the second head measurement reproduces the head configuration "
            f"({describe_configuration(changed)}), so the two head runs compare "
            "nothing. Same-job measurement invalid — a configuration A/B needs both "
            "configurations measured."
        )
    if set(moved) != set(changed):
        raise MeasurementInvalid(
            f"the two head measurements differ in {describe_configuration(moved)}, "
            f"but the captured base and the head differ in "
            f"{describe_configuration(changed)}. Same-job measurement invalid — only "
            "the configuration this diff changes may move between them."
        )
    base_config = _eval_config(base_doc)
    previous_config = _eval_config(previous_doc)
    wrong = {
        key: [base_config[key], previous_config.get(key)]
        for key in moved
        if key in base_config and base_config[key] != previous_config.get(key)
    }
    if wrong:
        raise MeasurementInvalid(
            "the second head measurement does not reproduce the captured base "
            f"configuration ({describe_configuration(wrong)}). Same-job measurement "
            "invalid — the A/B must hold the previous configuration, not a third one."
        )
    return moved


def _metric(report: dict, name: str) -> float | None:
    value = (report.get("metrics") or {}).get(name)
    return None if value is None else float(value)


def _eval_rows(base_doc: dict, head_doc: dict, metrics: Iterable[str]) -> list[Row]:
    """One row per gating metric, plus a report-only row for the leak count."""
    wanted = list(metrics)
    names = wanted + [
        name
        for name in ("unanswerable_distractor_leaks",)
        if name not in wanted and _metric(base_doc, name) is not None
    ]
    rows: list[Row] = []
    for name in names:
        before, after = _metric(base_doc, name), _metric(head_doc, name)
        if before is None or after is None:
            raise MeasurementInvalid(f"selected metric {name} is missing.")
        rows.append(
            Row(
                name=name,
                base=before,
                head=after,
                higher_is_better=EVAL_METRIC_DIRECTION.get(name, True),
                gating=name in wanted,
            )
        )
    return rows


def _case_movement(base_doc: dict, head_doc: dict) -> list[dict[str, Any]]:
    """Per-case rank movement, so the PR comment can show what actually moved."""

    def ranks(report: dict) -> dict[str, Any]:
        return {
            str(record.get("id")): record.get("first_relevant_rank")
            for record in report.get("queries") or []
        }

    before, after = ranks(base_doc), ranks(head_doc)
    return [
        {
            "id": case_id,
            "rank_before": before[case_id],
            "rank_after": after[case_id],
        }
        for case_id in sorted(set(before) & set(after))
        if before[case_id] != after[case_id]
    ]


def compare(
    base_doc: dict,
    head_doc: dict,
    *,
    stat: str = "min",
    metrics: Iterable[str] = EVAL_GATE_METRICS,
    host: str | None = None,
    expected_benchmarks: Iterable[str] | None = None,
    require_common_harness: bool = False,
    head_base_config: dict | None = None,
) -> Result:
    """Pair two measurements from one job into rows, or say why there is no verdict.

    ``head_base_config`` is the head's code measured under the captured base
    configuration. It is only consulted when the two sides disagree on the
    retrieval configuration, because that is the one case where comparing the
    base revision with the head measures the wrong thing.
    """
    base_shape, head_shape = shape(base_doc), shape(head_doc)
    if base_shape != head_shape:
        raise MeasurementInvalid(
            f"the captured base is a {base_shape} file, the head a {head_shape} "
            "file. Same-job measurement invalid — the two sides measured "
            "different things."
        )
    if head_base_config is not None and shape(head_base_config) != EVAL_SHAPE:
        raise MeasurementInvalid(
            "the second head measurement is not an indexed eval report, so it "
            "cannot be the same code under another configuration."
        )
    if base_shape == EVAL_SHAPE:
        from indexed.eval.report_validation import report_problems

        sides = [("base", base_doc), ("head", head_doc)]
        if head_base_config is not None:
            sides.append(("head-base-config", head_base_config))
        problems = [
            problem for label, doc in sides for problem in report_problems(doc, label)
        ]
        if problems:
            raise MeasurementInvalid("; ".join(problems))
        for label, doc in sides:
            if doc["config"]["rerank"]:
                text_value(doc["config"].get("reranker_model"), "config.reranker_model")
        for cache_name in ("embedding_model_cache", "reranker_model_cache"):
            identities = [
                _cache_identity(
                    doc,
                    cache_name,
                    required=cache_name == "embedding_model_cache"
                    or doc["config"]["rerank"],
                )
                for _, doc in sides
            ]
            if len(set(identities)) != 1:
                raise MeasurementInvalid(f"{cache_name} model identity differs.")
        identities = [
            _harness_identity(doc, required=require_common_harness) for _, doc in sides
        ]
        if len(set(identities)) != 1:
            raise MeasurementInvalid("common evaluator harness identity differs.")
        for label, doc in sides:
            if doc["metrics"]["errors"]:
                raise MeasurementInvalid(
                    f"{label} report contains errored cases; gate denominators are incomplete."
                )
    _gate_numbers(base_doc)
    _gate_numbers(head_doc)
    if head_base_config is not None:
        _gate_numbers(head_base_config)
    _check_same_machine(base_doc, head_doc, host, also=head_base_config)

    if base_shape == EVAL_SHAPE:
        _check_same_experiment(base_doc, head_doc)
        changed = configuration_changes(base_doc, head_doc)
        result = Result(shape=EVAL_SHAPE, unit="points", stat="metric")
        if changed:
            if head_base_config is None:
                raise MeasurementInvalid(
                    f"the retrieval configuration differs "
                    f"({describe_configuration(changed)}), so the base revision and "
                    "the head are two different experiments. A configuration change "
                    "is judged against the same code under both configurations, never "
                    "across revisions: this run needs a second head measurement under "
                    "the captured base configuration (--head-base-config), and none "
                    "was supplied. Same-job measurement invalid — no verdict on this diff."
                )
            result.config_changes = _check_configuration_ab(
                base_doc, head_base_config, head_doc, changed
            )
            result.comparison = "configurations"
            before_doc, after_doc = head_base_config, head_doc
        else:
            if head_base_config is not None:
                result.warnings.append(
                    "the two sides share a retrieval configuration, so the second "
                    "head measurement was not used; two revisions were compared."
                )
            before_doc, after_doc = base_doc, head_doc
        result.rows = _eval_rows(before_doc, after_doc, metrics)
        result.cases = _case_movement(before_doc, after_doc)
        if not result.gating_rows:
            raise MeasurementInvalid(
                "the two reports share no gating metric, so the A/B measured "
                "nothing. Same-job measurement invalid — this is a harness bug, "
                "not a verdict."
            )
        return result

    _check_same_benchmark_corpus(base_doc, head_doc)
    return _benchmark_result(base_doc, head_doc, stat, expected_benchmarks)


def table(result: Result) -> str:
    """Fixed-width table: absolute numbers on both sides, then the movement."""
    if result.shape == EVAL_SHAPE:
        lines = [
            f"{'metric':<34} {'base':>10} {'head':>10} {'delta':>10} verdict",
            "-" * 88,
        ]
        for row in result.rows:
            verdict = "report only" if not row.gating else "gate"
            if row in result.regressions:
                verdict = "OVER"
            lines.append(
                f"{row.name:<34} {row.base:>10.4f} {row.head:>10.4f} "
                f"{row.delta:>+10.4f} {verdict}"
            )
        return "\n".join(lines)

    lines = [
        f"{'benchmark':<64} {'base ' + result.stat:>14} "
        f"{'head ' + result.stat:>14} {'change':>9}",
        "-" * 104,
    ]
    for row in result.rows:
        lines.append(
            f"{row.name:<64} {row.base * 1000:>8.2f}ms {row.head * 1000:>8.2f}ms "
            f"{row.change_pct:>+8.1f}%"
        )
    return "\n".join(lines)


def verdict_line(result: Result, tolerance: float) -> str:
    """One line naming the verdict and its unit, printed and summarised alike."""
    if result.regressions:
        worst = max(result.regressions, key=lambda row: row.worse_by(result.unit))
        return (
            f"gate verdict: FAIL ({len(result.regressions)}/{len(result.gating_rows)} "
            f"{result.unit} over {tolerance:g} of the captured base; worst "
            f"{worst.name} {worst.worse_by(result.unit):+.4g})"
        )
    return (
        f"gate verdict: PASS ({len(result.gating_rows)} {'benchmarks' if result.shape == BENCHMARK_SHAPE else 'measurements'} within "
        f"{tolerance:g} of the captured base, {result.unit})"
    )


def summary_markdown(
    result: Result,
    tolerance: float,
    base_label: str,
    head_label: str,
    base_doc: dict | None = None,
    head_doc: dict | None = None,
) -> str:
    """GitHub job-summary section for the A/B, fingerprints included."""
    title = (
        "## Retrieval gate: same-job A/B"
        if result.shape == EVAL_SHAPE
        else "## Benchmark gate: same-job A/B"
    )
    lines = [
        title,
        "",
        "Both sides measured in this job on this runner, back to back, so the "
        "machine cancels out of the ratio.",
        "",
    ]
    if result.comparison == "configurations":
        lines += [
            "**This diff changes the retrieval configuration**, so the comparison is the "
            "same code under both configurations — the merge result measured once under "
            "the captured base configuration and once under this diff's "
            f"({describe_configuration(result.config_changes)}). Comparing the base "
            "revision would have measured two eras, not this switch.",
            "",
        ]
    lines += [
        "| Side | Revision | Fingerprint |",
        "|---|---|---|",
        f"| captured base | `{base_label}` | `{fingerprint(base_doc) if base_doc else '?'}` |",
        f"| merge result | `{head_label}` | `{fingerprint(head_doc) if head_doc else '?'}` |",
        "",
    ]
    if result.shape == EVAL_SHAPE:
        first, second = (
            ("Same code, base configuration", "Same code, this diff's configuration")
            if result.comparison == "configurations"
            else ("Captured base", "Merge result")
        )
        lines += [
            f"Comparing hit-rate@k and MRR with an absolute tolerance of "
            f"{tolerance:g} metric points; the distractor-leak count is reported.",
            "",
            f"| Metric | {first} | {second} | Delta | Verdict |",
            "|---|---|---|---|---|",
        ]
        for row in result.rows:
            if row in result.regressions:
                verdict = "**over tolerance**"
            else:
                verdict = "within" if row.gating else "report only"
            lines.append(
                f"| `{row.name}` | {row.base:.4f} | {row.head:.4f} "
                f"| {row.delta:+.4f} | {verdict} |"
            )
        if result.cases:
            lines += ["", "<details><summary>Per-case rank movement</summary>", ""]
            for case in result.cases:
                lines.append(
                    f"- `{case['id']}`: rank {case['rank_before']} -> "
                    f"{case['rank_after']}"
                )
            lines.append("</details>")
    else:
        lines += [
            f"Comparing the {result.stat} of each benchmark.",
            "",
            "| Benchmark | Captured base | Merge result | Change | Verdict |",
            "|---|---|---|---|---|",
        ]
        for row in result.rows:
            verdict = "**over tolerance**" if row in result.regressions else "within"
            lines.append(
                f"| `{row.name}` | {row.base * 1000:.2f} ms | "
                f"{row.head * 1000:.2f} ms | {row.change_pct:+.1f}% | {verdict} |"
            )
    lines.append("")
    if result.regressions:
        lines.append(
            f"**Verdict: FAIL** — {len(result.regressions)} of "
            f"{len(result.gating_rows)} measurements regressed past "
            f"{tolerance:g} against their own captured base."
        )
    else:
        lines.append(
            f"**Verdict: PASS** — {len(result.gating_rows)} measurements within "
            f"{tolerance:g} of their own captured base."
        )
    for warning in result.warnings:
        lines.append(f"- {warning}")
    return "\n".join(lines) + "\n"


def _side(doc: dict, label: str) -> dict[str, Any]:
    """One side of the A/B, as the PR comment and the artifact record it."""
    return {
        "label": label,
        "revision": (doc.get("environment") or {}).get("indexed_git_rev"),
        "fingerprint": fingerprint(doc),
        "interpreter": interpreter(doc),
    }


def result_json(
    result: Result,
    tolerance: float,
    base_doc: dict,
    head_doc: dict,
    base_label: str,
    head_label: str,
) -> dict[str, Any]:
    """Machine-readable A/B for the PR comment (``indexed.eval.ab.v1``)."""
    return {
        "schema": "indexed.eval.ab.v1",
        "kind": result.shape,
        "verdict": "fail" if result.regressions else "pass",
        "tolerance": tolerance,
        "unit": result.unit,
        "comparison": result.comparison,
        "config_changes": result.config_changes,
        "base": _side(base_doc, base_label),
        "head": _side(head_doc, head_label),
        "metrics": [
            {
                "name": row.name,
                "base": row.base,
                "head": row.head,
                "delta": row.delta,
                "gating": row.gating,
                "verdict": "over" if row in result.regressions else "within",
            }
            for row in result.rows
        ],
        "cases": result.cases,
        "warnings": result.warnings,
        "invalid_reasons": [],
    }


def diff_config(base_path: str, head_path: str) -> int:
    """Print ``true`` or ``false``: did these two reports change the experiment?

    The job asks before it measures the head a second time, so an ordinary PR
    pays nothing for a case it does not hit. An unusable report is exit 2, never
    a quiet ``false``.
    """
    try:
        documents = []
        for label, path in (("captured base", base_path), ("head", head_path)):
            doc = json.loads(Path(path).read_text())
            object_value(doc, "report")
            if shape(doc) != EVAL_SHAPE:
                raise MeasurementInvalid(
                    f"the {label} file is not an indexed eval report, so it has no "
                    "retrieval configuration to compare."
                )
            documents.append(doc)
        changed = configuration_changes(*documents)
    except (OSError, ValueError, OverflowError, MeasurementInvalid) as exc:
        print(f"::error title=Configuration diff invalid::{exc}")
        return INVALID_EXIT
    if changed:
        print(
            f"retrieval configuration changes: {describe_configuration(changed)}",
            file=sys.stderr,
        )
    print("true" if changed else "false")
    return PASS_EXIT


def spread(paths: list[str]) -> int:
    """Report the run-to-run spread of the gating metrics across repeats.

    Several observations of one tree on one runner are what make a tolerance a
    measurement instead of a preference: the gate's constant has to exceed the
    movement the harness produces on its own.
    """
    docs: list[dict] = []
    try:
        for path in paths:
            docs.append(json.loads(Path(path).read_text()))
    except (OSError, ValueError) as exc:
        print(f"::error title=Variance probe invalid::cannot read a result file: {exc}")
        return INVALID_EXIT
    if len(docs) < 2:
        print("::error title=Variance probe invalid::need at least two runs")
        return INVALID_EXIT
    try:
        for doc in docs:
            compare(docs[0], doc)
    except MeasurementInvalid as exc:
        print(f"::error title=Variance probe invalid::{exc}")
        return INVALID_EXIT
    if len({fingerprint(doc) for doc in docs}) != 1:
        print(
            "::error title=Variance probe invalid::the repeats ran on different machines"
        )
        return INVALID_EXIT

    for name in EVAL_GATE_METRICS:
        values = [value for doc in docs if (value := _metric(doc, name)) is not None]
        if not values:
            print(f"{name:<8} no measurement")
            continue
        print(
            f"{name:<8} spread {max(values) - min(values):.6f} "
            f"({min(values):.4f}..{max(values):.4f} over {len(values)} runs)"
        )

    def ranks(doc: dict) -> dict[str, Any]:
        return {
            str(record.get("id")): record.get("first_relevant_rank")
            for record in doc.get("queries") or []
        }

    every = [ranks(doc) for doc in docs]
    moved = sorted(
        case_id
        for case_id in set().union(*every)
        if len({mapping.get(case_id) for mapping in every}) > 1
    )
    print(f"cases with a rank difference across repeats: {len(moved)}")
    for case_id in moved:
        print(f"  {case_id}: {[mapping.get(case_id) for mapping in every]}")
    return PASS_EXIT


def stamp_corpus(result_path: Path, corpus_root: Path) -> int:
    """Record the measured fixture set in the result file a job just wrote.

    This is the writer half of the corpus guard: the revision that produced the
    numbers digests its OWN fixture tree, so a PR that changes the corpus shows
    up as two identities rather than as a regression.
    """
    try:
        doc = json.loads(result_path.read_text())
        object_value(doc, "report")
        if shape(doc) != BENCHMARK_SHAPE:
            raise MeasurementInvalid(
                f"{result_path} is a {shape(doc)} file, not a pytest-benchmark result."
            )
        doc[CORPUS_KEY] = corpus_identity(corpus_root)
    except (OSError, ValueError, OverflowError, MeasurementInvalid) as exc:
        print(f"::error title=Benchmark corpus identity invalid::{exc}")
        return INVALID_EXIT
    result_path.write_text(json.dumps(doc, indent=2) + "\n")
    identity = doc[CORPUS_KEY]
    print(
        f"benchmark corpus: {identity['sha256'][:12]} over {identity['files']} "
        f"files in {corpus_root}"
    )
    return PASS_EXIT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare captured-base and head measurements from one job."
    )
    parser.add_argument("--base", help="captured-base result JSON")
    parser.add_argument("--head", help="head result JSON")
    parser.add_argument(
        "--spread",
        nargs="+",
        metavar="REPORT",
        help="report the run-to-run spread across repeats of one tree instead of gating",
    )
    parser.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help=(
            "how far the head may move against its own captured base before it is a "
            "regression: percent of the base for benchmarks (default 20), absolute "
            f"metric points for retrieval reports (default {EVAL_TOLERANCE})"
        ),
    )
    parser.add_argument(
        "--stat",
        choices=("min", "median", "mean", "max"),
        default="min",
        help="pytest-benchmark statistic to compare (default: min, the noise-free round)",
    )
    parser.add_argument(
        "--metric",
        action="append",
        choices=tuple(EVAL_METRIC_DIRECTION),
        help="retrieval metric the gate decides on (repeatable; default hit_rate, mrr)",
    )
    parser.add_argument("--expected-benchmark", action="append", default=[])
    parser.add_argument(
        "--require-common-harness",
        action="store_true",
        help="require complete common instrumentation identity for CI evaluation",
    )
    parser.add_argument("--summary", help="append the markdown summary to this file")
    parser.add_argument("--out", help="write the machine-readable A/B result here")
    parser.add_argument("--base-label", default="captured base", help="summary label")
    parser.add_argument("--head-label", default="merge result", help="summary label")
    parser.add_argument(
        "--host-fingerprint",
        help=(
            "fingerprint of the runner that produced both files; required to "
            "adopt a report written before environment.machine existed, and "
            "validated against it when present"
        ),
    )
    parser.add_argument(
        "--show-host-fingerprint",
        action="store_true",
        help="print this machine's fingerprint and exit (the job's identity)",
    )
    parser.add_argument(
        "--stamp-corpus",
        metavar="RESULT",
        help=(
            "record the measured fixture set in this pytest-benchmark result file "
            "and exit; the writer half of the corpus-identity check"
        ),
    )
    parser.add_argument(
        "--head-base-config",
        metavar="REPORT",
        help=(
            "the head's own code measured under the captured base configuration; "
            "required to judge a diff whose retrieval configuration changed"
        ),
    )
    parser.add_argument(
        "--diff-config",
        action="store_true",
        help=(
            "print true or false for --base and --head: do they disagree on the "
            "retrieval configuration? The job uses this to skip the extra measurement."
        ),
    )
    parser.add_argument(
        "--corpus-root",
        help="fixture set the benchmarks read (default tests/benchmarks/fixtures)",
    )
    args = parser.parse_args(argv)

    if args.show_host_fingerprint:
        print(host_fingerprint())
        return PASS_EXIT
    if args.stamp_corpus:
        return stamp_corpus(
            Path(args.stamp_corpus),
            Path(args.corpus_root) if args.corpus_root else DEFAULT_CORPUS_ROOT,
        )
    if args.spread:
        return spread(args.spread)
    if args.diff_config:
        if not args.base or not args.head:
            parser.error("--diff-config needs --base and --head")
        return diff_config(args.base, args.head)
    if not args.base or not args.head:
        parser.error("--base and --head are required unless --spread is given")

    base_doc = head_doc = head_base_config = None
    adopted: list[str] = []
    try:
        if args.tolerance is not None and (
            not math.isfinite(args.tolerance) or args.tolerance < 0
        ):
            raise MeasurementInvalid("tolerance must be finite and nonnegative.")
        base_doc = json.loads(Path(args.base).read_text())
        head_doc = json.loads(Path(args.head).read_text())
        documents = [base_doc, head_doc]
        if args.head_base_config:
            head_base_config = json.loads(Path(args.head_base_config).read_text())
            documents.append(head_base_config)
        for doc in documents:
            object_value(doc, "report")
            if shape(doc) == EVAL_SHAPE:
                from indexed.eval.report_validation import report_problems

                problems = report_problems(doc, "report")
                if problems:
                    raise MeasurementInvalid("; ".join(problems))
            note = adopt_host_machine(doc, args.host_fingerprint or "")
            if note:
                adopted.append(note)
        result = compare(
            base_doc,
            head_doc,
            stat=args.stat,
            metrics=args.metric or EVAL_GATE_METRICS,
            host=args.host_fingerprint,
            expected_benchmarks=args.expected_benchmark,
            require_common_harness=args.require_common_harness,
            head_base_config=head_base_config,
        )
        tolerance = args.tolerance
        if tolerance is None:
            tolerance = EVAL_TOLERANCE if result.shape == EVAL_SHAPE else 20.0
    except (OSError, ValueError, OverflowError, MeasurementInvalid) as exc:
        print(f"::error title=Same-job measurement invalid::{exc}")
        if args.out:
            Path(args.out).write_text(
                json.dumps(
                    {
                        "schema": "indexed.eval.ab.v1",
                        "kind": None,
                        "verdict": "invalid",
                        "tolerance": args.tolerance
                        if args.tolerance is not None and math.isfinite(args.tolerance)
                        else None,
                        "unit": None,
                        "comparison": None,
                        "config_changes": {},
                        "base": {"label": args.base_label},
                        "head": {"label": args.head_label},
                        "metrics": [],
                        "cases": [],
                        "warnings": [],
                        "invalid_reasons": [str(exc)],
                    },
                    allow_nan=False,
                    indent=2,
                )
                + "\n"
            )
        return INVALID_EXIT

    print(f"base: {args.base}")
    print(f"head: {args.head}")
    if args.head_base_config:
        print(f"head under the captured base configuration: {args.head_base_config}")
    if result.comparison == "configurations":
        print(
            "comparison: same code under both configurations "
            f"({describe_configuration(result.config_changes)})"
        )
    if args.host_fingerprint:
        print(f"job CPU fingerprint: {args.host_fingerprint}")
    print(f"base CPU fingerprint: {fingerprint(base_doc)}")
    print(f"head CPU fingerprint: {fingerprint(head_doc)}")
    print(f"base python: {interpreter(base_doc)}")
    print(f"head python: {interpreter(head_doc)}")
    if result.shape == BENCHMARK_SHAPE:
        for label, doc in (("base", base_doc), ("head", head_doc)):
            identity = recorded_corpus(doc, label)
            print(
                f"{label} corpus: {identity['sha256'][:12]} ({identity['files']} files)"
            )

    result.warnings[:0] = adopted
    result.decide(tolerance)

    for warning in result.warnings:
        print(f"::warning::{warning}")
    print(table(result))

    print(verdict_line(result, tolerance))
    if result.regressions:
        title = (
            "Retrieval regression"
            if result.shape == EVAL_SHAPE
            else "Benchmark regression"
        )
        for row in result.regressions:
            moved = (
                f"{row.delta:+.4f} metric points"
                if result.unit == "points"
                else f"{row.change_pct:+.1f}%"
            )
            print(
                f"::error title={title}::{row.name} is {moved} against its own "
                f"captured base ({row.base:g} -> {row.head:g}), tolerance "
                f"{tolerance:g}."
            )
        exit_code = REGRESSION_EXIT
    else:
        exit_code = PASS_EXIT

    if args.out:
        Path(args.out).write_text(
            json.dumps(
                result_json(
                    result,
                    tolerance,
                    base_doc,
                    head_doc,
                    args.base_label,
                    args.head_label,
                ),
                indent=2,
            )
            + "\n"
        )
    if args.summary:
        path = Path(args.summary)
        with path.open("a") as handle:
            handle.write(
                summary_markdown(
                    result,
                    tolerance,
                    args.base_label,
                    args.head_label,
                    base_doc,
                    head_doc,
                )
            )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
