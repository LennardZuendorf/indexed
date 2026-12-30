"""Exercise the paired developer protocol without contacting a model provider."""

import json
from pathlib import Path

import pytest

from scripts import developer_eval_compare as compare


def test_pairs_repeat_each_task_and_reverse_order():
    rows = compare.pair_schedule(["lookup", "patch"], seed=16, repeats=2)
    assert rows == compare.pair_schedule(["lookup", "patch"], seed=16, repeats=2)
    for case in ("lookup", "patch"):
        for arms in (("ordinary", "baseline"), ("baseline", "candidate")):
            orders = [
                row.arms
                for row in rows
                if row.case == case and set(row.arms) == set(arms)
            ]
            assert set(orders) == {arms, arms[::-1]}


def test_comparison_requires_both_arms_without_mutating_blind_labels(tmp_path):
    arm_rows = [
        {
            "id": "one",
            "status": "ok",
            "kind": "lookup",
            "case": "lookup",
            "pair": 0,
            "arm": "ordinary",
            "seconds": 3,
            "calls": 2,
            "usage": {"input_tokens": 6, "output_tokens": 9},
            "indexed_calls": 0,
        },
        {
            "id": "two",
            "status": "ok",
            "kind": "lookup",
            "case": "lookup",
            "pair": 0,
            "arm": "baseline",
            "seconds": 4,
            "calls": 1,
            "usage": {"input_tokens": 5, "output_tokens": 4},
            "indexed_calls": 1,
        },
    ]
    plan = {"schedule": [{"case": "lookup", "arms": ["ordinary", "baseline"]}]}
    labels = {
        key: {"correct": True, "citation_supported": value}
        for key, value in [("one", False), ("two", True)]
    }
    report = compare.score_study(arm_rows, plan, labels)
    assert report["pairs"][0]["delta"]["success"] == 1
    assert report["pairs"][0]["delta"]["seconds"] == 1
    assert report["pairs"][0]["delta"]["indexed_calls"] == 1
    assert report["pairs"][0]["after"]["citation_supported"] is True
    assert report["pairs"][0]["before"]["citation_supported"] is False
    with pytest.raises(ValueError, match="measured usage"):
        compare.score_study([{**arm_rows[0], "usage": {}}, arm_rows[1]], plan, labels)
    with pytest.raises(ValueError, match="incomplete"):
        compare.score_study(arm_rows[:1], plan, {"one": labels["one"]})


def test_export_contains_no_arm_identity(tmp_path: Path):
    comparison = tmp_path / "out"
    comparison.mkdir()
    compare.write_blind(
        comparison,
        [
            {
                "id": "6b21",
                "case": "patch",
                "kind": "patch",
                "answer": "Patch complete",
                "patch": "diff --git a/repo/scope.py b/repo/scope.py\n",
                "arm": "candidate",
                "seconds": 1.0,
                "status": "ok",
                "indexed_calls": 2,
            }
        ],
    )
    data = json.loads((comparison / "blind.json").read_bytes())
    assert data == {
        "6b21": {
            "case": "patch",
            "kind": "patch",
            "answer": "Patch complete",
            "patch": "diff --git a/repo/scope.py b/repo/scope.py\n",
        }
    }
    assert "candidate" not in (comparison / "blind.json").read_text()


def test_patch_acceptance_runs_the_hidden_test_on_a_clean_replay(tmp_path, monkeypatch):
    from argparse import Namespace
    import sys

    root = Path(__file__).resolve().parents[2]
    args = Namespace(
        fixture=root / "eval/developer/paired",
        corpus=root / "eval/evidence/corpus",
        codex=Path("codex"),
    )
    submission = tmp_path / "submission"
    revision = compare._copy_project(args.fixture / "project", args.corpus, submission)
    code = submission / "repo/scope.py"
    code.write_text(
        code.read_text()
        .replace("configured_default):", "configured_default, *, allow_fallback=True):")
        .replace(
            "return configured_default",
            "return configured_default if allow_fallback else None",
        )
    )
    patch = compare._git(submission, "diff", revision)
    monkeypatch.setattr(
        compare,
        "_protected_command",
        lambda _codex, _cwd, *cmd: [sys.executable, *cmd[1:]],
    )
    grading = tmp_path / "grading"
    assert compare._accept_patch(args, grading, patch, revision, tmp_path)
    assert not (submission / ".indexed-paired-acceptance.py").exists()


def test_failed_install_preflight_leaves_an_incomplete_study(tmp_path, monkeypatch):
    from argparse import Namespace

    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "tasks.json").write_text(json.dumps({"lookup": {"kind": "lookup"}}))
    path_arguments = {
        name: tmp_path / name
        for name in (
            "corpus",
            "codex",
            "hf_home",
            "baseline_indexed",
            "candidate_indexed",
            "baseline_wheel",
            "candidate_wheel",
            "out",
        )
    }
    args = Namespace(
        fixture=fixture, cases=None, timeout=1, seed=7, repeats=1, **path_arguments
    )
    monkeypatch.setattr(compare, "_copy_project", lambda *args: "fixture-revision")

    def missing_install(*args):
        raise FileNotFoundError("missing candidate wheel")

    monkeypatch.setattr(compare, "_verify_install", missing_install)
    assert compare.run_study(args) == 2
    assert json.loads((args.out / "blind.json").read_bytes()) == {}
    assert json.loads((args.out / "status.json").read_bytes()) == {
        "complete": False,
        "expected_turns": 4,
        "recorded_turns": 0,
        "reason": "missing candidate wheel",
    }
