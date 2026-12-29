"""Tests for ``scripts/check_release_dist.py`` — the guard on what gets published.

Why this file exists: the release run for ``v0.4.0`` failed with

    ::error::dist/ holds artifacts beyond the expected wheel + sdist
    indexed_sh-0.4.0-py3-none-any.whl
    indexed_sh-0.4.0.tar.gz

— a refusal that printed exactly the two files it demanded. ``uv build`` writes a
one-byte ``dist/.gitignore`` beside the artifacts; the shell guard counted it
with ``find`` and then described the directory with ``ls -1``, which hides
dotfiles. The guard was never run against a real ``uv build``, so it had never
been right.

These tests pin the two properties that failure cost us: the entry the build tool
itself writes is not an artifact, and a refusal always shows the dotfiles that
caused it.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_release_dist.py"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "python-release-ci.yml"

VERSION = "0.4.0"
WHEEL = "indexed_sh-0.4.0-py3-none-any.whl"
SDIST = "indexed_sh-0.4.0.tar.gz"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_release_dist", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _built(dist: Path, *artifacts: str, gitignore: bool = True) -> Path:
    """A dist/ laid out the way `uv build --out-dir dist` leaves one."""
    dist.mkdir(parents=True, exist_ok=True)
    for name in artifacts:
        (dist / name).write_bytes(b"")
    if gitignore:
        (dist / ".gitignore").write_text("*", encoding="utf-8")
    return dist


def test_the_release_workflow_runs_this_script_and_not_an_inline_count() -> None:
    """No PR ever ran the release step, so its wiring is pinned here instead.

    The step that failed v0.4.0 was hand-written shell. Anything that counts the
    build directory has to count the way `uv build` fills it, and a script can
    be tested; shell inside a workflow is only ever exercised at release time.
    """
    workflow = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/check_release_dist.py --version" in workflow
    assert "find dist" not in workflow


def test_the_names_match_what_the_release_run_actually_built() -> None:
    module = _load()
    assert module.expected_distributions(module.project_name(ROOT), VERSION) == (
        WHEEL,
        SDIST,
    )


def test_the_build_tools_own_gitignore_is_not_an_artifact(tmp_path: Path) -> None:
    """The exact layout of a successful `uv build`: two artifacts + `.gitignore`."""
    module = _load()
    dist = _built(tmp_path / "dist", WHEEL, SDIST)
    assert (dist / ".gitignore").read_text(encoding="utf-8") == "*"
    assert module.problems(dist, "indexed-sh", VERSION) == []


def test_a_hidden_artifact_is_still_refused_and_reported(tmp_path: Path) -> None:
    """Only the build tool's own entry is exempt — a dotfile distribution is not."""
    module = _load()
    dist = _built(tmp_path / "dist", WHEEL, SDIST, ".indexed_sh-0.4.0.tar.gz.part")
    reasons = module.problems(dist, "indexed-sh", VERSION)
    assert len(reasons) == 1
    assert ".indexed_sh-0.4.0.tar.gz.part" in reasons[0]


def test_a_second_wheel_built_beside_the_release_is_refused(tmp_path: Path) -> None:
    module = _load()
    dist = _built(
        tmp_path / "dist", WHEEL, SDIST, "indexed_sh-0.4.0.post1-py3-none-any.whl"
    )
    reasons = module.problems(dist, "indexed-sh", VERSION)
    assert len(reasons) == 1
    assert "beyond the expected wheel + sdist" in reasons[0]
    assert "0.4.0.post1" in reasons[0]


def test_a_dist_that_does_not_carry_the_tag_is_refused(tmp_path: Path) -> None:
    """hatch-vcs can resolve to `0.4.0.post3+g<sha>` on a dirty or shallow tree."""
    module = _load()
    dist = _built(tmp_path / "dist", "indexed_sh-0.4.0.post3+g1a2b3c4-py3-none-any.whl")
    reasons = module.problems(dist, "indexed-sh", VERSION)
    assert len(reasons) == 2  # both expected names are absent, and that one is extra
    assert any("does not carry version 0.4.0" in reason for reason in reasons)


def test_the_cli_refuses_with_the_dotfiles_visible(tmp_path: Path) -> None:
    """The message that cost a release run an hour of log reading must not recur."""
    dist = _built(tmp_path / "dist", WHEEL, ".partial-download")
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--version",
            VERSION,
            "--dist-dir",
            str(dist),
            "--project-root",
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "::error::" in completed.stderr
    assert ".partial-download" in completed.stderr
    assert "dist/ holds:" in completed.stderr


def test_the_cli_accepts_a_correct_build(tmp_path: Path) -> None:
    dist = _built(tmp_path / "dist", WHEEL, SDIST)
    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--version",
            VERSION,
            "--dist-dir",
            str(dist),
            "--project-root",
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert f"wheel + sdist for {VERSION}" in completed.stdout
