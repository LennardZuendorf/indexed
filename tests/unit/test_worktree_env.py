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

pytestmark = [
    pytest.mark.integration,  # real git repositories and the real bash helper
    pytest.mark.skipif(
        shutil.which("git") is None or shutil.which("bash") is None,
        reason="git and bash are required",
    ),
]


def _env(**overrides: str) -> dict[str, str]:
    # Inherited GIT_* (a hook or a fixture) would retarget these commands at the caller's repo.
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    env.update(overrides)
    return env


def _git(cwd: Path, *args: str) -> None:
    command = [
        "git",
        "-c",
        "user.email=test@example.com",
        "-c",
        "user.name=test-agent",
        *args,
    ]
    subprocess.run(
        command, cwd=cwd, check=True, capture_output=True, text=True, env=_env()
    )


def _repository_with_worktree(
    tmp_path: Path,
    *,
    repo_name: str = "repo",
    worktree_name: str = "worktree",
    separate_git_dir: bool = False,
) -> tuple[Path, Path]:
    repo = tmp_path / repo_name
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "fixture"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    init = ["init", "-q"]
    if separate_git_dir:
        init.append(f"--separate-git-dir={tmp_path / 'metadata.git'}")
    _git(tmp_path, *init, str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    (repo / ".venv" / "bin").mkdir(parents=True)
    fake_python = repo / ".venv" / "bin" / "python"
    fake_python.write_text("", encoding="utf-8")
    fake_python.chmod(0o755)
    worktree = tmp_path / worktree_name
    _git(repo, "worktree", "add", "-q", "-b", "wt/card", str(worktree))
    return repo, worktree


def _run(cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT)], cwd=cwd, capture_output=True, text=True, env=_env(**env)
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
    assert "export UV_NO_SYNC" not in result.stdout
    assert "export PYTHONPATH" not in result.stdout
    assert "unset UV_NO_SYNC" in result.stdout


def test_main_checkout_clears_a_worktree_pythonpath(tmp_path: Path) -> None:
    repo, _ = _repository_with_worktree(tmp_path)
    stale = str(tmp_path / ".worktrees" / "t_card" / "src")

    result = _run(repo, PYTHONPATH=stale)

    assert "unset PYTHONPATH" in result.stdout


def test_main_checkout_leaves_an_unrelated_pythonpath_alone(tmp_path: Path) -> None:
    repo, _ = _repository_with_worktree(tmp_path)

    result = _run(repo, PYTHONPATH="/opt/elsewhere/lib")

    assert "unset PYTHONPATH" not in result.stdout


def test_missing_shared_environment_is_an_error(tmp_path: Path) -> None:
    repo, worktree = _repository_with_worktree(tmp_path)
    shutil.rmtree(repo / ".venv")

    result = _run(worktree)

    assert result.returncode != 0
    assert "uv sync --all-groups" in result.stderr


def test_separate_git_dir_refuses_instead_of_guessing(tmp_path: Path) -> None:
    """`git worktree list` reports the metadata dir as the main worktree in this layout, so the
    helper must refuse rather than point UV_PROJECT_ENVIRONMENT at `metadata.git/.venv`."""
    _, worktree = _repository_with_worktree(tmp_path, separate_git_dir=True)

    result = _run(worktree)

    assert result.returncode != 0
    assert "cannot locate the main checkout" in result.stderr


def test_paths_with_spaces_survive_eval(tmp_path: Path) -> None:
    repo, worktree = _repository_with_worktree(
        tmp_path, repo_name="repo with space", worktree_name="work tree"
    )
    result = _run(worktree)
    assert result.returncode == 0, result.stderr

    probe = subprocess.run(
        [
            "bash",
            "-c",
            'eval "$1"; printf "%s\\n%s\\n" "$UV_PROJECT_ENVIRONMENT" "$PYTHONPATH"',
            "bash",
            result.stdout,
        ],
        cwd=worktree,
        capture_output=True,
        text=True,
        env=_env(),
    )

    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.splitlines() == [f"{repo}/.venv", f"{worktree}/src"]
