"""The change-detection rules and the final CI gate, as tables."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci_changes.py"
_spec = importlib.util.spec_from_file_location("ci_changes", SCRIPT)
assert _spec is not None and _spec.loader is not None
ci = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci)


@pytest.mark.parametrize(
    "paths, parts",
    [
        (["docs/spec/tech.md", "docs/superpowers/plans/x.md"], "spec"),
        (["README.md", "docs/reference/search-output.md"], "spec"),
        (["skills/index-use/SKILL.md"], "lint spec test e2e"),
        (["src/indexed/cli/app.py"], "lint spec test e2e"),
        (["src/indexed/core/engine.py"], "lint spec test e2e eval"),
        (["eval/m2/corpus/code/orbit/a.py"], "spec test eval"),
        (["eval/developer/questions.json"], "spec test"),
        (["scripts/developer_eval_workflows.py"], "lint spec test"),
        (["scripts/measure_history.py"], "lint spec test"),
        (["tests/unit/indexed/mcp/test_server.py"], "lint spec test"),
        (["tests/e2e/run.sh"], "lint spec e2e"),
        (["tests/integration/conftest.py"], "lint spec audit test e2e eval"),
        (["uv.lock"], "lint spec audit test e2e eval"),
        (["scripts/ci_changes.py"], "lint spec audit test e2e eval"),
        (["some/new/file.txt"], "lint spec audit test e2e eval"),
        (["docs/spec/plan.md", "src/indexed/mcp/server.py"], "lint spec test e2e"),
        ([], "lint spec audit test e2e eval"),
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


def test_push_never_runs_the_pr_only_retrieval_gate() -> None:
    assert ci.detect("push", None) == set(ci.PARTS) - {"eval"}


def test_rename_and_delete_report_every_side(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=git_repo, check=True, capture_output=True)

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
    needs = {job: {"result": results.get(job, "success")} for job in ci.JOBS}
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
        (_needs({"lint": "skipped"}, lint="false", spec="false", audit="false"), True),
        (_needs({"eval": "skipped"}), False),
        (_needs({"lint": "skipped"}, lint="false", audit="false"), False),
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
