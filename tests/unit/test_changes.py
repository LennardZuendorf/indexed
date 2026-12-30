"""The change-detection rules and the final CI gate, as tables."""

from __future__ import annotations

import importlib.util
import subprocess
from functools import partial
from pathlib import Path

import pytest

from tests.conftest import run_git

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "changes.py"
_spec = importlib.util.spec_from_file_location("changes", SCRIPT)
assert _spec is not None and _spec.loader is not None
ci = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci)


@pytest.mark.parametrize(
    "paths, parts",
    [
        (["docs/spec/tech.md", "docs/superpowers/plans/x.md"], "spec"),
        (["docs/spec/features/project-init/product.md"], "spec lint test"),
        (["README.md", "docs/reference/search-output.md"], ""),
        (["skills/index-use/SKILL.md"], "lint test e2e"),
        (["src/indexed/cli/install.py"], "lint test e2e"),
        (["src/indexed/eval/runner.py"], "lint test e2e eval"),
        (["src/indexed/connectors/files/connector.py"], "lint test e2e eval"),
        (
            ["src/indexed/connectors/files/files_document_converter.py"],
            "lint test e2e eval bench",
        ),
        (["src/indexed/config/cli.py"], "lint test e2e"),
        (["src/indexed/config/commands/get.py"], "lint test e2e"),
        # Speed-relevant: the engine and what `index search` runs.
        (["src/indexed/core/engine.py"], "lint test e2e eval bench"),
        (["src/indexed/parsing/router.py"], "lint test e2e eval bench"),
        (["src/indexed/cli/app.py"], "lint test e2e bench"),
        (["src/indexed/config/service.py"], "lint test e2e bench"),
        (["src/indexed/cli/knowledge/commands/search.py"], "lint test e2e bench"),
        (["src/indexed/cli/knowledge/commands/remove.py"], "lint test e2e"),
        (["src/indexed/utils/onnx_embedding.py"], "lint test e2e bench"),
        (["tests/benchmarks/test_e2e_performance.py"], "lint test bench"),
        # The benchmark action commits saved results: nothing to check.
        ([".benchmarks/baselines/main/amd-epyc-7763.json"], ""),
        (["eval/m2/corpus/code/orbit/a.py"], "test eval"),
        (["eval/developer/questions.json"], "test"),
        (["scripts/developer_eval_workflows.py"], "lint test"),
        (["scripts/measure_history.py"], "lint test"),
        (["tests/unit/indexed/mcp/test_server.py"], "lint test"),
        (["tests/e2e/run.sh"], "lint e2e"),
        ([".github/workflows/weekly.yml"], "lint"),
        (["tests/integration/conftest.py"], "lint test e2e eval bench"),
        (["uv.lock"], "lint spec audit test e2e eval bench"),
        (["scripts/changes.py"], "lint spec audit test e2e eval bench"),
        (["some/new/file.txt"], "lint spec audit test e2e eval bench"),
        (["docs/spec/plan.md", "src/indexed/mcp/server.py"], "lint spec test e2e"),
        ([], "lint spec audit test e2e eval bench"),
    ],
)
def test_changed_files_select_parts(paths: list[str], parts: str) -> None:
    assert ci.select(paths) == set(parts.split())


@pytest.mark.parametrize(
    "event, base",
    [
        ("workflow_dispatch", None),
        ("schedule", "HEAD"),
        ("pull_request", None),
        ("pull_request", "0" * 40),
        ("pull_request", "no-such-ref"),
    ],
)
def test_unknown_comparison_runs_everything(event: str, base: str | None) -> None:
    assert ci.detect(event, base) == set(ci.PARTS)


def test_push_never_runs_the_pr_only_comparisons() -> None:
    assert ci.detect("push", None) == set(ci.PARTS) - {"eval", "bench"}


def test_local_check_leaves_the_benchmark_to_ci(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = []

    def fake_run(command: list[str]) -> subprocess.CompletedProcess:
        ran.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(ci.subprocess, "run", fake_run)

    assert ci.check(run_all=True, base_ref="unused") == 0
    assert ran == [["task", part] for part in ci.PARTS if part != "bench"]
    assert "only CI runs: bench" in capsys.readouterr().out


def test_rename_and_delete_report_every_side(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = partial(run_git, git_repo)
    (git_repo / "src").mkdir()
    (git_repo / "src" / "a.py").write_text("x = 1\n" * 20)
    (git_repo / "gone").write_text("bye\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("tag", "base")
    (git_repo / "docs").mkdir()
    git("mv", "src/a.py", "docs/a.py")
    git("rm", "-q", "gone")
    git("commit", "-qm", "move")
    (git_repo / "new").write_text("untracked\n")
    monkeypatch.chdir(git_repo)

    assert set(ci.changed_paths("base", worktree=False)) == {
        "src/a.py",
        "docs/a.py",
        "gone",
    }
    assert "new" in ci.changed_paths("base", worktree=True)


def _needs(results: dict[str, str], **outputs: str) -> dict:
    wanted = {part: "true" for part in ci.PARTS} | outputs
    needs = {part: {"result": results.get(part, "success")} for part in ci.PARTS}
    needs["changes"] = {
        "result": results.get("changes", "success"),
        "outputs": wanted,
    }
    return needs


@pytest.mark.parametrize(
    "needs, passes",
    [
        (_needs({}), True),
        (_needs({"eval": "skipped"}, eval="false"), True),
        (
            _needs(
                {"spec": "skipped", "audit": "skipped"}, spec="false", audit="false"
            ),
            True,
        ),
        (_needs({"eval": "skipped"}), False),
        (_needs({"bench": "skipped"}, bench="false"), True),
        (_needs({"bench": "failure"}), False),
        (_needs({"spec": "skipped"}, audit="false"), False),
        (_needs({"audit": "failure"}), False),
        (_needs({"test": "skipped"}, test=""), False),
        (_needs({"test": "failure"}, test="false"), False),
        (_needs({"e2e": "cancelled"}), False),
        (_needs({"changes": "failure"}), False),
        (_needs({"changes": "skipped"}), False),
        ({}, False),
    ],
)
def test_gate(needs: dict, passes: bool) -> None:
    assert (ci.gate(needs) == []) is passes


def test_every_part_is_a_ci_job_the_gate_waits_for() -> None:
    workflow = (SCRIPT.parents[1] / ".github/workflows/ci.yml").read_text()
    needed = workflow.split("\n  ci:\n")[1].split("needs: [")[1].split("]")[0]
    assert {job.strip() for job in needed.split(",")} == {"changes", *ci.PARTS}
