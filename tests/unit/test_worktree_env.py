"""The worktree helper must point a card worktree at the repository's one environment.

A linked worktree carries its own ``pyproject.toml``, so ``uv`` gives it its own ``.venv``
(5.4 GB with the ML stack) unless ``UV_PROJECT_ENVIRONMENT`` points at the main checkout.
``scripts/worktree-env.sh`` prints those exports; these tests pin the contract.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "worktree-env.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("bash") is None,
    reason="git and bash are required",
)


def _env() -> dict[str, str]:
    # Inherited GIT_* (a hook or a fixture) would retarget these commands at the caller's repo.
    return {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=test-agent",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )


def _repository_with_worktree(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    (repo / ".venv" / "bin").mkdir(parents=True)
    fake_python = repo / ".venv" / "bin" / "python"
    fake_python.write_text("", encoding="utf-8")
    fake_python.chmod(0o755)
    worktree = tmp_path / "worktree"
    _git(repo, "worktree", "add", "-q", "-b", "wt/card", str(worktree))
    return repo, worktree


def _run(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT)], cwd=cwd, capture_output=True, text=True, env=_env()
    )


def test_worktree_shares_the_main_checkout_environment(tmp_path: Path) -> None:
    repo, worktree = _repository_with_worktree(tmp_path)

    result = _run(worktree)

    assert result.returncode == 0, result.stderr
    exports = result.stdout.splitlines()
    assert f"export UV_PROJECT_ENVIRONMENT={repo}/.venv" in exports
    assert "export UV_NO_SYNC=1" in exports
    assert f"export PYTHONPATH={worktree}/src" in exports
    assert f"{worktree}/.venv" not in result.stdout


def test_main_checkout_keeps_the_right_to_sync(tmp_path: Path) -> None:
    repo, _ = _repository_with_worktree(tmp_path)

    result = _run(repo)

    assert result.returncode == 0, result.stderr
    assert f"export UV_PROJECT_ENVIRONMENT={repo}/.venv" in result.stdout
    assert "UV_NO_SYNC" not in result.stdout
    assert "PYTHONPATH" not in result.stdout


def test_missing_shared_environment_is_an_error(tmp_path: Path) -> None:
    repo, worktree = _repository_with_worktree(tmp_path)
    shutil.rmtree(repo / ".venv")

    result = _run(worktree)

    assert result.returncode != 0
    assert "uv sync --all-groups" in result.stderr
