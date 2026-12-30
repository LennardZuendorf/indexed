"""Exercise the local scheduler with short, model-free subprocesses."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from scripts import release_check as release
from scripts import release_check_steps as steps


def command(code: str) -> tuple[str, ...]:
    return (sys.executable, "-c", code)


def manifest(out: Path) -> dict:
    return json.loads((out / "manifest.json").read_text())


def test_independent_lanes_continue_and_failure_takes_precedence(tmp_path):
    out = tmp_path / "run"
    lanes = (
        release.Lane("failure", command("raise SystemExit(7)")),
        release.Lane(
            "dependent", command("raise SystemExit(9)"), requires=("failure",)
        ),
        release.Lane("independent", command("print('done')")),
        release.Lane("missing"),
        release.Lane("optional", required=False),
        release.Lane("excluded", selected=False, required=False),
    )

    assert release.run(lanes, tmp_path, out, jobs=2) == 1
    report = manifest(out)
    assert report["schema"] == "indexed.release-check/1"
    states = {name: lane["state"] for name, lane in report["lanes"].items()}
    assert states == {
        "failure": "fail",
        "dependent": "blocked",
        "independent": "pass",
        "missing": "blocked",
        "optional": "blocked",
        "excluded": "not_selected",
    }
    assert report["lanes"]["failure"]["returncode"] == 7
    assert (out / "lanes/independent/stdout.log").read_text().strip() == "done"
    assert "**Exit 1**" in (out / "summary.md").read_text()


@pytest.mark.parametrize(
    ("lane", "exit_code"),
    [
        ("missing", 2),
        ("omitted", 2),
        ("optional", 0),
        ("partial", 2),
    ],
)
def test_complete_verdict_requires_all_required_lanes(tmp_path, lane, exit_code):
    variants = {
        "missing": release.Lane("verification"),
        "omitted": release.Lane("verification", selected=False),
        "optional": release.Lane("verification", selected=False, required=False),
        "partial": release.Lane(
            "verification",
            command("print('unit smoke')"),
            incomplete_reason="integration unavailable",
        ),
    }
    assert (
        release.run(
            (release.Lane("passing", command("pass")), variants[lane]),
            tmp_path,
            tmp_path / "run",
            jobs=1,
        )
        == exit_code
    )


def test_capacity_and_run_directories(tmp_path):
    hold_slot = command(
        "from pathlib import Path\n"
        "with Path('lock').open('x'):\n"
        "    import time\n"
        "    time.sleep(0.1)\n"
        "Path('lock').unlink()\n"
    )
    lanes = (release.Lane("first", hold_slot), release.Lane("second", hold_slot))
    with pytest.raises(ValueError, match="jobs"):
        release.run(lanes, tmp_path, tmp_path / "bad", jobs=0)
    assert not (tmp_path / "bad").exists()

    first = tmp_path / "first"
    second = tmp_path / "second"
    assert release.run(lanes, tmp_path, first, jobs=1) == 0
    first_receipt = (first / "manifest.json").read_bytes()
    with pytest.raises(FileExistsError):
        release.run(lanes, tmp_path, first, jobs=1)
    assert release.run(lanes, tmp_path, second, jobs=1) == 0
    assert (first / "manifest.json").read_bytes() == first_receipt


def test_model_lanes_reserve_shared_resource_even_with_free_worker_slots(tmp_path):
    child = command(
        "import time; from pathlib import Path; "
        "lock = Path('model'); lock.touch(exist_ok=False); "
        "time.sleep(0.1); lock.unlink()"
    )
    lanes = tuple(
        release.Lane(name, child, resource_pool="model") for name in ("first", "second")
    )

    assert release.run(lanes, tmp_path, tmp_path / "run", jobs=2) == 0


def test_nested_test_workers_use_requested_shared_slots_and_run_after_failed_workflow(
    tmp_path,
):
    unit_command = command(
        "import os; from pathlib import Path; "
        "assert os.environ['PYTEST_XDIST_AUTO_NUM_WORKERS'] == '2'; "
        "assert Path('ended').exists()"
    )
    workflow = command(
        "from pathlib import Path; Path('ended').touch(); raise SystemExit(1)"
    )
    lanes = (
        release.Lane("tests", unit_command, slots=2, after=("workflow",)),
        release.Lane("workflow", workflow),
    )
    out = tmp_path / "run"
    assert release.run(lanes, tmp_path, out, jobs=3) == 1
    assert manifest(out)["lanes"]["tests"]["state"] == "pass"


def test_pytest_exit_two_cannot_be_mistaken_for_missing_cached_dependencies(tmp_path):
    child = command(
        "print('collection cannot import an offline cache helper'); raise SystemExit(2)"
    )
    with pytest.raises(steps.Failed, match="exited 2"):
        steps.execute(*child, cwd=tmp_path)
    with pytest.raises(steps.Blocked, match="exited 2"):
        steps.execute(*child, cwd=tmp_path, incomplete_codes=(2,))


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX process groups")
def test_interrupt_stops_descendants_and_keeps_final_report(tmp_path):
    out = tmp_path / "run"
    marker = tmp_path / "survivor"
    ready = tmp_path / "ready"
    grandchild = (
        f"import pathlib,time; time.sleep(2); pathlib.Path({str(marker)!r}).touch()"
    )
    child = (
        "import pathlib,subprocess,sys,time; "
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}]); "
        f"pathlib.Path({str(ready)!r}).touch(); time.sleep(30)"
    )
    runner = (
        "from pathlib import Path; "
        "from scripts.release_check import Lane, run; "
        f"raise SystemExit(run((Lane('working', {command(child)!r}), "
        f"Lane('waiting', {command('raise SystemExit(7)')!r})), "
        f"Path({str(tmp_path)!r}), Path({str(out)!r}), jobs=1))"
    )
    process = subprocess.Popen([sys.executable, "-c", runner])
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists()
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=5) == 2
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    assert manifest(out)["lanes"]["working"]["state"] == "interrupted"
    assert manifest(out)["lanes"]["waiting"]["state"] == "interrupted"
    assert "**Exit 2**" in (out / "summary.md").read_text()
    time.sleep(2)
    assert not marker.exists()


def test_unprovisioned_commands_are_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(release.shutil, "which", lambda name: None)
    monkeypatch.setattr(release, "__file__", str(tmp_path / "release_check.py"))
    out = tmp_path / "run"

    assert release.run(release._lanes(out), tmp_path, out, jobs=3) == 2

    lanes = manifest(out)["lanes"]
    assert lanes["tests"]["state"] == "blocked"
    assert "source" in lanes["tests"]["reason"]
    assert lanes["package"]["state"] == "blocked"
    assert lanes["host_opencode"]["state"] == "blocked"
    assert lanes["lint"]["state"] == "blocked"
    assert lanes["agent_trials"]["state"] == "not_selected"


def test_comparison_exit_two_retains_blocked_receipt(tmp_path):
    child = (
        "import os; from pathlib import Path; "
        "Path(os.environ['INDEXED_RELEASE_WORK'], 'receipt.json').write_text("
        """'{"reason": "model input hashes differ"}'); """
        "raise SystemExit(2)"
    )
    out = tmp_path / "run"
    lanes = (release.Lane("compare", command(child), incomplete_codes=(2,)),)

    assert release.run(lanes, tmp_path, out, jobs=1) == 2
    row = manifest(out)["lanes"]["compare"]
    assert row["state"] == "blocked"
    assert row["reason"] == "model input hashes differ"
    assert row["receipt"] == {"reason": row["reason"]}


def test_timing_waits_for_every_parallel_lane(tmp_path):
    independent = command(
        "import time; from pathlib import Path; time.sleep(0.2); Path('complete').touch()"
    )
    timing = command("from pathlib import Path; assert Path('complete').exists()")
    lanes = (
        release.Lane("timing", timing, exclusive=True),
        release.Lane("independent", independent),
    )
    assert release.run(lanes, tmp_path, tmp_path / "run", jobs=4) == 0


def test_tag_moving_away_from_known_good_baseline_is_rejected(monkeypatch, tmp_path):
    versions = iter(("1" * 40, "2" * 40))
    monkeypatch.setattr(
        release.subprocess, "check_output", lambda *args, **kw: next(versions)
    )

    with pytest.raises(ValueError, match=release.BASELINE_V050):
        release._provenance(tmp_path, "v0.5.0")


def test_release_profiles_do_not_inherit_checkout_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/other/checkout/src")
    monkeypatch.setenv("CODEX_HOME", "/real/codex")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    environments = [release._environment(path, {}) for path in (first, second)]
    for env in environments:
        assert not {"PYTHONPATH", "CODEX_HOME", "GITHUB_TOKEN"} & env.keys()
        assert env["HF_HUB_OFFLINE"] == env["UV_OFFLINE"] == "1"
    assert environments[0]["HOME"] != environments[1]["HOME"]
    assert environments[0]["TMPDIR"] != environments[1]["TMPDIR"]


def test_timing_calibrates_with_baseline_samples_and_rejects_mismatched_model(tmp_path):
    def capture(role, index, seconds, model="pinned"):
        path = tmp_path / f"{role}-{index}.json"
        path.write_text(
            json.dumps(
                {
                    "fixture": {"tree_sha256": "fixture"},
                    "settings": {"runtime": "warm"},
                    "provenance": {
                        "embedding_model": model,
                        "neural_model": "reranker",
                        "platform": "test-platform",
                        "python_version": "3.14.10",
                    },
                    "timings": [
                        {"operation": operation, "seconds": seconds}
                        for operation in steps.TIMING_REQUIRED - {"cli-cold-startup"}
                    ],
                }
            )
        )
        return {
            "role": role,
            "capture": str(path),
            "warmup": False,
            "cold_startup_seconds": seconds,
        }

    calibration = [
        capture("baseline", index, seconds) for index, seconds in enumerate((0.8, 1.0))
    ]
    limits = steps.calibrated_limits(calibration)
    assert limits["operations"]["cli-cold-startup"][
        "limit_p95_seconds"
    ] == pytest.approx(1.4)
    measurements = [capture("baseline", "a", 0.9), capture("candidate", "b", 1.2)]
    summary = steps.timing_summary(measurements, calibration)
    assert summary["cli-cold-startup"]["p95_delta_seconds"] == pytest.approx(0.3)
    with pytest.raises(steps.Blocked, match="different fixtures, models"):
        steps.timing_summary(
            [measurements[0], capture("candidate", "mismatch", 1.2, model="changed")],
            calibration,
        )


def test_paired_report_requires_exact_wheel_digests_and_every_arm():
    wheels = {"baseline": "a" * 64, "candidate": "b" * 64}
    tasks = "c" * 64
    acceptance = "f" * 64
    fixture = "e" * 40
    score = {"status": "ok", "success": 1}
    report = {
        "schema": "indexed.developer-paired-score/1",
        "wheels": wheels,
        "task_sha256": tasks,
        "acceptance_sha256": acceptance,
        "labels_sha256": "d" * 64,
        "fixture_tree": fixture,
        "model": "configured",
        "reasoning": "high",
        "complete": True,
        "cases": ["lookup"],
        "repeats": 1,
        "pairs": [
            {
                "case": "lookup",
                "arms": arms,
                "before": score,
                "after": score,
                "comparable": True,
            }
            for arms in (["ordinary", "baseline"], ["baseline", "candidate"])
        ],
    }

    steps.verify_paired_report(report, wheels, {"lookup"}, tasks, acceptance, fixture)
    with pytest.raises(steps.Blocked, match="exact wheels"):
        steps.verify_paired_report(
            report,
            {"baseline": "f" * 64, "candidate": wheels["candidate"]},
            {"lookup"},
            tasks,
            acceptance,
            fixture,
        )
    with pytest.raises(steps.Blocked, match="frozen fixture identity"):
        steps.verify_paired_report(
            report, wheels, {"lookup"}, tasks, acceptance, "g" * 40
        )
    report["pairs"].pop()
    with pytest.raises(steps.Blocked, match="every case, arm and repetition"):
        steps.verify_paired_report(
            report, wheels, {"lookup"}, tasks, acceptance, fixture
        )


def test_timed_out_lane_keeps_a_final_report_and_runs_independent_check(tmp_path):
    out = tmp_path / "run"
    lanes = (
        release.Lane(
            "hung", command("import time; time.sleep(60)"), timeout_seconds=0.1
        ),
        release.Lane("independent", command("pass")),
    )

    assert release.run(lanes, tmp_path, out, jobs=1) == 2
    report = manifest(out)
    assert report["final"]
    assert report["lanes"]["hung"]["state"] == "blocked"
    assert "Timed out" in report["lanes"]["hung"]["reason"]
    assert report["lanes"]["independent"]["state"] == "pass"


def test_completed_lane_stops_lingering_descendants(tmp_path):
    marker = tmp_path / "survivor"
    grandchild = (
        f"import pathlib,time; time.sleep(1); pathlib.Path({str(marker)!r}).touch()"
    )
    parent = (
        "import subprocess,sys; "
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])"
    )

    assert (
        release.run(
            (release.Lane("completed", command(parent)),),
            tmp_path,
            tmp_path / "run",
            jobs=1,
        )
        == 0
    )
    time.sleep(1)
    assert not marker.exists()
