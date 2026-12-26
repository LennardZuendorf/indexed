"""Tests for ``scripts/benchmark_ab.py`` — the same-job retrieval gate.

The gate's verdict must not depend on which runner the job landed on, so this
proof does not either: it feeds the comparator two synthetic
``indexed.eval.report.v1`` files and asserts the verdict. A drop past the
tolerance (``EVAL_TOLERANCE``, in metric points) fails, a smaller one passes, and
a machine mismatch is a harness bug (its own exit code), never a regression and
never a pass.
"""

from __future__ import annotations

import copy
import json
import platform
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "benchmark_ab.py"


def run_files(base_path: Path, head_path: Path, *extra: str):
    """Run the comparator over two files exactly as CI does."""
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--base",
            str(base_path),
            "--head",
            str(head_path),
            *extra,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def run(tmp_path: Path, base: dict, head: dict, *extra: str):
    """Write both files and run the comparator exactly as CI does."""
    base_path = tmp_path / "base.json"
    head_path = tmp_path / "head.json"
    base_path.write_text(json.dumps(base))
    head_path.write_text(json.dumps(head))
    return run_files(base_path, head_path, *extra)


def assert_invalid(proc):
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "Same-job measurement invalid" in proc.stdout
    assert "gate verdict" not in proc.stdout
    assert "Traceback" not in proc.stderr


@pytest.mark.parametrize("tolerance", ["nan", "inf", "-inf", "-1"])
def test_invalid_tolerance_cannot_waive_regression(tmp_path: Path, tolerance: str):
    base, head = eval_report(0.82, 0.69), eval_report(0.6, 0.5)
    proc = run(tmp_path, base, head, "--tolerance=" + tolerance)
    assert_invalid(proc)


def test_zero_tolerance_is_valid(tmp_path: Path):
    base, head = eval_report(0.82, 0.69), eval_report(0.81, 0.69)
    proc = run(tmp_path, base, head, "--tolerance", "0")
    assert proc.returncode == 1, proc.stdout + proc.stderr


EVAL_CPU = "AMD EPYC 7763 64-Core Processor"
CORPUS = "a" * 64
CASES = "b" * 64


def eval_report(
    hit_rate: float,
    mrr: float,
    *,
    leak: int = 2,
    cpu: str = EVAL_CPU,
    case_set: str = CASES,
    revision: str = "abc1234",
) -> dict:
    """Build complete evidence first; negative tests mutate exactly one field."""
    from indexed.eval.metrics import aggregate, score_case

    queries = []
    for number in range(104):
        relevant = ["target.md"] if number < 100 else []
        rank = (
            (1 if number < int(mrr * 100) else 2) if number < int(hit_rate * 100) else 6
        )
        ranked = (
            [f"other-{i}.md" for i in range(rank - 1)] + ["target.md"]
            if relevant
            else (["decoy.md"] if number < 100 + leak else [])
        )
        query = score_case(
            case_id=f"q{number}",
            query="question",
            ranked_doc_ids=ranked,
            relevant=relevant,
            distractors=[] if relevant else ["decoy.md"],
            k=5,
        )
        query.update(
            provenance="fixture",
            rationale="target answers question",
            elapsed_ms=1.0,
            ranking=[
                dict(rank=i, doc=doc, chunk=0, score=0.9, score_kind="cosine")
                for i, doc in enumerate(ranked, 1)
            ],
        )
        queries.append(query)
    return dict(
        schema="indexed.eval.report.v1",
        generated_at="2026-11-02T10:00:00+00:00",
        corpus=dict(tree_sha256=CORPUS, source_repo_rev="rev", files=[]),
        case_set=dict(sha256=case_set, path="cases.json", cases=len(queries)),
        config=dict(
            collection="eval-corpus",
            engine="2",
            top_k=5,
            max_docs=10,
            rerank=False,
            embedding_model="sentence-transformers/all-MiniLM-L6-v2",
            score_kind="cosine",
        ),
        metrics=aggregate(queries, 5),
        queries=queries,
        failures=[],
        environment=dict(
            python="3.13.18",
            platform="Linux-6.11.0-1018-azure-x86_64-with-glibc2.39",
            indexed_version="test",
            embedding_model_cache=dict(
                cache_dir="/cache",
                present=True,
                weights=["model.safetensors"],
                selected_snapshot="same",
            ),
            machine=dict(
                cpu=dict(brand_raw=cpu, arch="x86_64", count=4), system="Linux"
            ),
            indexed_git_rev=revision,
        ),
    )


def test_eval_head_five_points_down_fails(tmp_path: Path):
    """The red proof: a hit-rate drop past the measured tolerance is a failing verdict."""
    proc = run(
        tmp_path,
        eval_report(0.82, 0.69),
        eval_report(0.77, 0.65),
    )

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "gate verdict: FAIL" in proc.stdout
    assert "::error title=Retrieval regression::" in proc.stdout
    assert "hit_rate is -0.0500 metric points" in proc.stdout


def test_eval_head_one_point_down_passes(tmp_path: Path):
    """A move inside the measured spread is not a regression."""
    proc = run(tmp_path, eval_report(0.82, 0.69), eval_report(0.81, 0.68))

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "gate verdict: PASS" in proc.stdout


def test_eval_leak_count_is_reported_not_gated(tmp_path: Path):
    """Leaks are informative by ruling (#204): the gate decides on hit-rate and MRR."""
    proc = run(tmp_path, eval_report(0.82, 0.69), eval_report(0.82, 0.69, leak=4))

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "gate verdict: PASS" in proc.stdout
    assert "report only" in proc.stdout


def test_eval_both_fingerprints_are_printed(tmp_path: Path):
    """The evidence line: identical machine fingerprints, one per side."""
    proc = run(tmp_path, eval_report(0.82, 0.69), eval_report(0.82, 0.69))

    assert f"base CPU fingerprint: {EVAL_CPU}|x86_64|4|Linux" in proc.stdout
    assert f"head CPU fingerprint: {EVAL_CPU}|x86_64|4|Linux" in proc.stdout


def test_eval_different_machine_is_an_invalid_measurement(tmp_path: Path):
    """A machine mismatch is a harness bug with no verdict — not a red PR."""
    proc = run(
        tmp_path,
        eval_report(0.82, 0.69),
        eval_report(0.82, 0.69, cpu="AMD EPYC 9V74 96-Core Processor"),
    )

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "Same-job measurement invalid" in proc.stdout
    assert "gate verdict" not in proc.stdout


@pytest.mark.parametrize(
    "path,values",
    [
        (("cpu", "count"), [0, -4, True, "4", 4.0, None]),
        (("cpu", "brand_raw"), ["", " ", 7, None]),
        (("cpu", "arch"), ["", None]),
        (("system",), ["", None]),
    ],
)
def test_eval_unnamed_machine_is_invalid_even_when_both_sides_agree(
    tmp_path: Path, path, values
):
    """Two equal gaps do not prove that both sides ran on one machine."""
    for value in values:
        reports = eval_report(0.82, 0.69), eval_report(0.82, 0.69)
        for report in reports:
            parent = report["environment"]["machine"]
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = value
        proc = run(tmp_path, *reports)
        assert_invalid(proc)
        assert ".".join(path) in proc.stdout, value


@pytest.mark.parametrize(
    "head,verdict,row",
    [
        (0.77, "**Verdict: FAIL**", "| -0.0500 | **over tolerance** |"),
        (0.81, "**Verdict: PASS**", "| -0.0100 | within |"),
    ],
)
def test_eval_summary_is_appended_with_verdict_and_sources(
    tmp_path: Path, head: float, verdict: str, row: str
):
    """The job summary names both sources, their machine and the verdict."""
    summary = tmp_path / "summary.md"
    summary.write_text("earlier step\n")
    run(
        tmp_path,
        eval_report(0.82, 0.69),
        eval_report(head, 0.69),
        *("--summary", str(summary)),
        *("--base-label", "origin/main @ abc1234", "--head-label", "merge @ def5678"),
    )

    text = summary.read_text()
    assert text.startswith("earlier step\n## Retrieval gate: same-job A/B")
    machine = f"`{EVAL_CPU}|x86_64|4|Linux` |"
    assert f"| captured base | `origin/main @ abc1234` | {machine}" in text
    assert f"| merge result | `merge @ def5678` | {machine}" in text
    assert f"| `hit_rate` | 0.8200 | {head:.4f} {row}" in text
    assert verdict in text


@pytest.mark.parametrize("side", ["captured base", "head"])
def test_a_file_that_is_no_eval_report_is_named(tmp_path: Path, side: str):
    other = {"benchmarks": []}
    report = eval_report(0.82, 0.69)
    pair = (other, report) if side == "captured base" else (report, other)
    proc = run(tmp_path, *pair)

    assert_invalid(proc)
    assert f"the {side} is not an indexed eval report" in proc.stdout


def test_eval_different_case_set_is_an_invalid_measurement(tmp_path: Path):
    """Two different experiments are not a verdict on this diff."""
    proc = run(
        tmp_path,
        eval_report(0.82, 0.69),
        eval_report(0.95, 0.9, case_set="c" * 64),
    )

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "the pinned case set differs" in proc.stdout


def test_eval_out_json_carries_verdict_and_revisions(tmp_path: Path):
    """The PR comment reads its verdict and both revisions from this file."""
    out = tmp_path / "eval-ab.json"
    proc = run(
        tmp_path,
        eval_report(0.82, 0.69, revision="base123"),
        eval_report(0.77, 0.65, revision="head456"),
        "--out",
        str(out),
        "--base-label",
        "origin/main @ base123",
    )

    assert proc.returncode == 1, proc.stdout + proc.stderr
    document = json.loads(out.read_text())
    assert document["schema"] == "indexed.eval.ab.v1"
    assert document["verdict"] == "fail"
    assert document["base"]["revision"] == "base123"
    assert document["head"]["revision"] == "head456"
    assert document["base"]["fingerprint"] == document["head"]["fingerprint"]
    assert {row["name"] for row in document["metrics"]} == {
        "hit_rate",
        "mrr",
        "unanswerable_distractor_leaks",
    }
    assert document["invalid_reasons"] == []


def test_spread_reports_run_to_run_variance(tmp_path: Path):
    """The tolerance's provenance: repeats of one tree, measured in one job."""
    paths = []
    for index in range(3):
        path = tmp_path / f"run{index}.json"
        path.write_text(json.dumps(eval_report(0.82, 0.69)))
        paths.append(str(path))

    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--spread", *paths],
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "hit_rate spread 0.000000 (0.8200..0.8200 over 3 runs)" in proc.stdout
    assert "mrr      spread 0.000000" in proc.stdout
    assert "cases with a rank difference across repeats: 0" in proc.stdout


# --- the bootstrap A/B: a merge base that predates environment.machine -----
#
# The PR that introduces the machine block is measured against a base written by
# code without it. The job knows its own machine, so it stamps that fingerprint
# into the legacy report — but only after the report's own platform string
# proves it was produced here. A report from another machine stays invalid.


def host_fingerprint() -> str:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--show-host-fingerprint"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.strip()


def legacy_report(hit_rate: float, mrr: float, *, machine_platform: str) -> dict:
    """A pre-machine-block retrieval report: platform string, no machine block."""
    doc = eval_report(hit_rate, mrr)
    doc["environment"].pop("machine")
    doc["environment"]["platform"] = machine_platform
    return doc


def test_eval_legacy_base_adopts_the_job_fingerprint(tmp_path: Path):
    """The bootstrap PR gates: the job names the host both sides ran on."""
    host = host_fingerprint()
    proc = run(
        tmp_path,
        legacy_report(0.82, 0.69, machine_platform=platform.platform()),
        legacy_report(0.81, 0.68, machine_platform=platform.platform()),
        "--host-fingerprint",
        host,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"job CPU fingerprint: {host}" in proc.stdout
    assert f"base CPU fingerprint: {host}" in proc.stdout
    assert f"head CPU fingerprint: {host}" in proc.stdout
    assert "adopted this job's fingerprint" in proc.stdout
    assert "gate verdict: PASS" in proc.stdout


def test_eval_legacy_report_from_another_machine_is_invalid(tmp_path: Path):
    """Adoption checks provenance: another host's platform string is refused."""
    proc = run(
        tmp_path,
        legacy_report(
            0.82, 0.69, machine_platform="Linux-6.11.0-1018-azure-x86_64-with-glibc2.39"
        ),
        legacy_report(0.82, 0.69, machine_platform=platform.platform()),
        "--host-fingerprint",
        host_fingerprint(),
    )

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "was not produced on this machine" in proc.stdout
    assert "gate verdict" not in proc.stdout


def test_eval_report_on_another_cpu_than_the_job_is_invalid(tmp_path: Path):
    """A recorded machine that disagrees with the runner is a harness bug."""
    proc = run(
        tmp_path,
        eval_report(0.82, 0.69),
        eval_report(0.82, 0.69),
        "--host-fingerprint",
        "Some Other CPU|x86_64|2|Linux",
    )

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "but this job runs on" in proc.stdout
    assert "gate verdict" not in proc.stdout


@pytest.mark.parametrize(
    "path,value",
    [
        (("queries",), []),
        (("queries",), {}),
        (("metrics", "hit_rate"), None),
        (("metrics", "mrr"), float("nan")),
        (("config", "embedding_model"), "different"),
        (("config", "score_kind"), "distance"),
        (("environment",), []),
        (("environment", "machine", "cpu"), []),
        (("queries", 0, "relevant"), ["different.md"]),
        (("queries", 0, "query"), "another question"),
        (("queries", 0, "id"), "changed-id"),
        (("queries", 0, "ranking", 0, "score"), float("nan")),
        (("metrics", "mrr"), 10**400),
        (("queries", 0, "ranking", 0, "score"), 10**400),
    ],
)
def test_eval_invalid_evidence_has_safe_invalid_json(tmp_path, path, value):
    base, head = eval_report(0.82, 0.69), eval_report(0.82, 0.69)
    parent = head
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = value
    out = tmp_path / "invalid.json"
    proc = run(tmp_path, base, head, "--out", str(out))
    assert_invalid(proc)
    assert json.loads(out.read_text())["verdict"] == "invalid"


@pytest.mark.parametrize(
    "value", [[], None, 7, {"schema": "indexed.eval.report.v1", "environment": []}]
)
def test_eval_bad_container_writes_invalid_json(tmp_path, value):
    out = tmp_path / "invalid.json"
    assert_invalid(run(tmp_path, value, eval_report(0.82, 0.69), "--out", str(out)))
    assert json.loads(out.read_text())["verdict"] == "invalid"


def test_eval_selected_metric_is_mandatory(tmp_path):
    base, head = eval_report(0.82, 0.69), eval_report(0.82, 0.69)
    for report in (base, head):
        del report["metrics"]["hit_rate"]
    assert_invalid(run(tmp_path, base, head))


def test_eval_mrr_regression_with_stable_hit_rate_fails(tmp_path):
    proc = run(tmp_path, eval_report(0.82, 0.69), eval_report(0.82, 0.59))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "mrr is -0.0500 metric points" in proc.stdout


def test_eval_changed_model_snapshot_is_invalid(tmp_path):
    base, head = eval_report(0.82, 0.69), eval_report(0.82, 0.69)
    head["environment"]["embedding_model_cache"]["selected_snapshot"] = "other"
    assert_invalid(run(tmp_path, base, head))


def test_eval_json_integer_limit_writes_invalid_result(tmp_path):
    base, head, out = (
        tmp_path / "base.json",
        tmp_path / "head.json",
        tmp_path / "invalid.json",
    )
    base.write_text('{"schema":"indexed.eval.report.v1","value":' + "9" * 5000 + "}")
    head.write_text(json.dumps(eval_report(0.82, 0.69)))
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--base",
            str(base),
            "--head",
            str(head),
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert_invalid(proc)
    assert json.loads(out.read_text())["verdict"] == "invalid"


_MISSING = object()


def instrumented_report():
    report = eval_report(0.82, 0.69)
    report["config"]["input_context_policy"] = "eval-corpus-relative-v1"
    report["environment"]["common_harness"] = {
        "revision": "a" * 40,
        "policy": "eval-corpus-relative-v1",
        "files_sha256": {"launcher": "b" * 64, "canonical_helper": "c" * 64},
    }
    return report


@pytest.mark.parametrize("side", ["base", "head", "both"])
@pytest.mark.parametrize("value", [[], None, 7, "bad"])
def test_malformed_reranker_cache_emits_invalid_json(tmp_path, side, value):
    base, head = instrumented_report(), instrumented_report()
    for label, report in (("base", base), ("head", head)):
        if side in (label, "both"):
            report["environment"]["reranker_model_cache"] = value
    out = tmp_path / "invalid.json"
    assert_invalid(run(tmp_path, base, head, "--out", str(out)))
    assert json.loads(out.read_text())["verdict"] == "invalid"


@pytest.mark.parametrize("side", ["head", "both"])
@pytest.mark.parametrize(
    "path,value",
    [
        (("embedding_model_cache", "selected_snapshot"), _MISSING),
        (("embedding_model_cache", "selected_snapshot"), []),
        (("embedding_model_cache", "selected_snapshot"), " "),
        (("embedding_model_cache", "weights"), []),
        (("common_harness", "revision"), _MISSING),
        (("common_harness", "revision"), "bad"),
        (("common_harness", "policy"), _MISSING),
        (("common_harness", "policy"), []),
        (("common_harness", "policy"), "other-policy"),
        (("common_harness", "files_sha256"), _MISSING),
        (("common_harness", "files_sha256"), []),
        (("common_harness", "files_sha256", "launcher"), _MISSING),
        (("common_harness", "files_sha256", "launcher"), "not-a-hash"),
        (("common_harness", "files_sha256", "canonical_helper"), "g" * 64),
    ],
)
def test_incomplete_gate_identity_emits_invalid_json(tmp_path, side, path, value):
    base, head = instrumented_report(), instrumented_report()
    for label, report in (("base", base), ("head", head)):
        if side not in (label, "both"):
            continue
        parent = report["environment"]
        for key in path[:-1]:
            parent = parent[key]
        if value is _MISSING:
            del parent[path[-1]]
        else:
            parent[path[-1]] = value
    out = tmp_path / "invalid.json"
    assert_invalid(run(tmp_path, base, head, "--out", str(out)))
    assert json.loads(out.read_text())["verdict"] == "invalid"


@pytest.mark.parametrize("active", [False, True])
def test_reranker_absence_is_compatible_only_when_inactive(tmp_path, active):
    base, head = instrumented_report(), instrumented_report()
    for report in (base, head):
        report["config"]["rerank"] = active
    out = tmp_path / "result.json"
    proc = run(tmp_path, base, head, "--out", str(out))
    if active:
        assert_invalid(proc)
        assert json.loads(out.read_text())["verdict"] == "invalid"
    else:
        assert proc.returncode == 0, proc.stdout + proc.stderr


def test_canonical_ci_requires_common_harness_but_local_remains_compatible(tmp_path):
    base, head = eval_report(0.82, 0.69), eval_report(0.82, 0.69)
    assert run(tmp_path, base, head).returncode == 0
    out = tmp_path / "invalid.json"
    assert_invalid(
        run(tmp_path, base, head, "--require-common-harness", "--out", str(out))
    )
    assert json.loads(out.read_text())["verdict"] == "invalid"
    assert (
        run(
            tmp_path,
            instrumented_report(),
            instrumented_report(),
            "--require-common-harness",
        ).returncode
        == 0
    )


def test_host_fingerprint_falls_back_after_readable_cpuinfo_without_model(monkeypatch):
    import runpy

    namespace = runpy.run_path(str(SCRIPT))
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda *args, **kwargs: "processor: 0\nCPU implementer: 0x41\n",
    )
    monkeypatch.setattr(namespace["platform"], "processor", lambda: "arm processor")
    assert namespace["host_fingerprint"]().startswith("arm processor|")


@pytest.mark.parametrize("both", [False, True])
def test_errored_query_cannot_disappear_from_gate_denominators(tmp_path, both):
    from indexed.eval.metrics import aggregate, score_case

    base, head = instrumented_report(), instrumented_report()
    for report in (base, head) if both else (head,):
        record = report["queries"][0]
        record.update(
            score_case(
                case_id=record["id"],
                query=record["query"],
                ranked_doc_ids=[],
                relevant=record["relevant"],
                distractors=record["distractors"],
                k=5,
                error="retrieval failed",
            )
        )
        record["ranking"] = []
        report["metrics"] = aggregate(report["queries"], 5)
        report["failures"] = [{"id": record["id"], "error": record["error"]}]
    out = tmp_path / "invalid.json"
    assert_invalid(run(tmp_path, base, head, "--out", str(out)))
    assert json.loads(out.read_text())["verdict"] == "invalid"


@pytest.mark.parametrize("failure", ["read", "adoption"])
def test_early_failure_always_writes_invalid_artifact(tmp_path, failure):
    out = tmp_path / "invalid.json"
    if failure == "adoption":
        base = legacy_report(0.82, 0.69, machine_platform="wrong platform")
        proc = run(
            tmp_path,
            base,
            eval_report(0.82, 0.69),
            "--host-fingerprint",
            host_fingerprint(),
            "--out",
            str(out),
        )
    else:
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--base",
                str(tmp_path / "absent.json"),
                "--head",
                str(tmp_path / "absent-head.json"),
                "--out",
                str(out),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    assert_invalid(proc)
    assert json.loads(out.read_text())["verdict"] == "invalid"


@pytest.mark.parametrize("path", [("corpus", "tree_sha256"), ("case_set", "sha256")])
def test_equal_missing_experiment_hashes_are_invalid(tmp_path, path):
    base, head = instrumented_report(), instrumented_report()
    for report in (base, head):
        del report[path[0]][path[1]]
    out = tmp_path / "invalid.json"
    assert_invalid(run(tmp_path, base, head, "--out", str(out)))
    assert json.loads(out.read_text())["verdict"] == "invalid"


def test_active_reranker_requires_model_identity_and_accepts_complete_cache(tmp_path):
    from copy import deepcopy

    base, head = instrumented_report(), instrumented_report()
    for report in (base, head):
        report["config"]["rerank"] = True
        report["environment"]["reranker_model_cache"] = deepcopy(
            report["environment"]["embedding_model_cache"]
        )
    out = tmp_path / "invalid.json"
    assert_invalid(run(tmp_path, base, head, "--out", str(out)))
    assert json.loads(out.read_text())["verdict"] == "invalid"
    for report in (base, head):
        report["config"]["reranker_model"] = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    assert run(tmp_path, base, head).returncode == 0


# --- retrieval gate: a configuration change is a same-code A/B ---------------
#
# When the configuration IS the diff, the base revision measured the previous
# default and the head measures the proposed one, so comparing the two
# revisions measures two eras, not the switch. The gate's experiment for that
# case is the head's code measured twice: once under the captured base
# configuration, once under the configuration this diff proposes.


def configuration_change_reports() -> tuple[dict, dict, dict]:
    """The head's code twice, plus the base revision it replaces.

    The base revision has no ``ranking`` switch at all (dense only, so its
    recorded ``score_kind`` is ``cosine``). The head adds the switch and
    defaults it to ``hybrid``; the third report is that same head revision with
    the switch set to the previous default.
    """
    base = eval_report(0.86, 0.86, revision="0ld0000")
    head = eval_report(0.96, 0.96, revision="new1111")
    head["config"].update(ranking="hybrid", score_kind="hybrid")
    previous = eval_report(0.86, 0.86, revision="new1111")
    previous["config"].update(ranking="dense", score_kind="cosine")
    return base, head, previous


def run_config_ab(tmp_path: Path, base: dict, head: dict, previous: dict, *extra: str):
    """Run the comparator with the second head measurement the gate requires."""
    base_path = tmp_path / "base.json"
    head_path = tmp_path / "head.json"
    previous_path = tmp_path / "head-base-config.json"
    for path, doc in ((base_path, base), (head_path, head), (previous_path, previous)):
        path.write_text(json.dumps(doc))
    return run_files(
        base_path, head_path, "--head-base-config", str(previous_path), *extra
    )


def test_a_configuration_change_is_judged_by_a_same_code_ab(tmp_path: Path):
    """The delta between two configurations of ONE revision is the verdict."""
    base, head, previous = configuration_change_reports()
    out = tmp_path / "ab.json"
    proc = run_config_ab(tmp_path, base, head, previous, "--out", str(out))

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "gate verdict: PASS" in proc.stdout
    # The switch's own delta is reported, not skipped: +0.10 hit-rate for free.
    assert "+0.1000" in proc.stdout
    assert "'dense' -> 'hybrid'" in proc.stdout
    assert "same code under both configurations" in proc.stdout
    result = json.loads(out.read_text())
    assert result["comparison"] == "configurations"
    # What the A/B moved: the switch, and the score kind it produced.
    assert result["config_changes"] == {
        "ranking": ["dense", "hybrid"],
        "score_kind": ["cosine", "hybrid"],
    }


def test_a_configuration_change_without_the_second_measurement_is_refused(
    tmp_path: Path,
):
    """The guard: a configuration change with no same-code half has no verdict."""
    base, head, _ = configuration_change_reports()
    proc = run(tmp_path, base, head)

    assert_invalid(proc)
    assert "second head measurement" in proc.stdout
    assert "--head-base-config" in proc.stdout
    # It names what moved, not just "drift".
    assert "ranking" in proc.stdout


def test_identical_configurations_still_compare_revisions(tmp_path: Path):
    """The ordinary path is untouched: same configuration, different revisions."""
    out = tmp_path / "ab.json"
    proc = run(
        tmp_path,
        eval_report(0.82, 0.69, revision="a" * 7),
        eval_report(0.77, 0.65, revision="b" * 7),
        "--out",
        str(out),
    )

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "hit_rate is -0.0500 metric points" in proc.stdout
    assert "gate verdict: FAIL" in proc.stdout
    result = json.loads(out.read_text())
    assert result["comparison"] == "revisions"
    assert result["config_changes"] == {}


def test_a_configuration_ab_measured_on_another_revision_is_refused(tmp_path: Path):
    """Same code is the whole experiment: an older revision is not a comparison."""
    base, head, previous = configuration_change_reports()
    previous["environment"]["indexed_git_rev"] = base["environment"]["indexed_git_rev"]
    proc = run_config_ab(tmp_path, base, head, previous)

    assert_invalid(proc)
    assert "same code under both configurations" in proc.stdout


def test_a_configuration_ab_may_move_only_the_configuration_the_diff_moves(
    tmp_path: Path,
):
    """A second measurement that also moves another knob measures something else."""
    base, head, previous = configuration_change_reports()
    previous["config"]["embedding_batch_size"] = 64
    proc = run_config_ab(tmp_path, base, head, previous)

    assert_invalid(proc)
    assert "embedding_batch_size" in proc.stdout


def test_a_configuration_ab_must_reproduce_the_captured_base_configuration(
    tmp_path: Path,
):
    """Naming the switch is not enough: the value has to be the previous one."""
    base, head, previous = configuration_change_reports()
    previous["config"]["score_kind"] = "distance"
    proc = run_config_ab(tmp_path, base, head, previous)

    assert_invalid(proc)
    assert "score_kind" in proc.stdout


def test_a_configuration_ab_that_reproduces_the_head_configuration_is_refused(
    tmp_path: Path,
):
    """Two identical measurements are not an A/B, whatever the labels say."""
    base, head, _ = configuration_change_reports()
    proc = run_config_ab(tmp_path, base, head, copy.deepcopy(head))

    assert_invalid(proc)
    assert "reproduces the head configuration" in proc.stdout


def test_config_diff_decides_whether_the_second_measurement_is_needed(tmp_path: Path):
    """Cheap detection, so an ordinary PR never pays for the extra measurement."""
    base, head, _ = configuration_change_reports()
    base_path = tmp_path / "base.json"
    head_path = tmp_path / "head.json"
    base_path.write_text(json.dumps(base))
    head_path.write_text(json.dumps(head))

    changed = run_files(base_path, head_path, "--diff-config")
    assert changed.returncode == 0, changed.stdout + changed.stderr
    assert changed.stdout.strip() == "true"
    assert "ranking" in changed.stderr

    head_path.write_text(json.dumps(copy.deepcopy(base)))
    same = run_files(base_path, head_path, "--diff-config")
    assert same.returncode == 0, same.stdout + same.stderr
    assert same.stdout.strip() == "false"
