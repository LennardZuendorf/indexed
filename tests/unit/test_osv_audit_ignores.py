"""Tests for ``scripts/osv_audit_ignores.py`` — the OSV exemption for pillow 13.0.0.

Why this file exists: ``CVE-2026-137940`` has no published fix, so the CI audit
has to be told to ignore it. An ignore flag is the one gate change that can hide
a real finding forever if it is written as a package-level exemption, so these
tests pin the two properties that keep it honest: it applies to **exactly** the
audited version, and it expires.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "osv_audit_ignores.py"
WORKFLOW = ROOT / ".github" / "workflows" / "python-cov.yml"

UNPATCHED = ("CVE-2026-137940",)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("osv_audit_ignores", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_exemption_is_keyed_to_the_exact_audited_version() -> None:
    module = _load()
    assert module.ignores_for("13.0.0") == UNPATCHED
    # Whitespace from a shell capture is not a different version.
    assert module.ignores_for("\n13.0.0\n") == UNPATCHED
    # A package-level exemption (ignore whenever the name is pillow) would keep
    # hiding this after a fixed release, a downgrade, or a re-published wheel.
    for other in (
        "13.0",
        "13.0.0.0",
        "13.0.0.post1",
        "13.0.1",
        "13.1.0",
        "14.0.0",
        "",
        "latest",
    ):
        assert module.ignores_for(other) == ()


def test_script_prints_flags_only_for_the_keyed_version() -> None:
    keyed = subprocess.run(
        [sys.executable, str(SCRIPT), "13.0.0"], capture_output=True, text=True
    )
    assert keyed.returncode == 0
    assert keyed.stdout.split() == [f"--ignore-vuln={a}" for a in UNPATCHED]

    other = subprocess.run(
        [sys.executable, str(SCRIPT), "13.0.1"], capture_output=True, text=True
    )
    assert other.returncode == 0
    assert other.stdout.strip() == ""

    wrong_argc = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True)
    assert wrong_argc.returncode == 2


def test_exemption_expires() -> None:
    module = _load()
    assert date.today() < module.REVIEW_BY, (
        f"The pillow exemption passed its review date ({module.REVIEW_BY}). "
        "Check whether a fixed pillow exists; if it does, raise the floor and delete "
        "the entry. If it does not, move REVIEW_BY and say why in docs/spec/lessons.md."
    )


def test_workflow_consults_the_script_and_hardcodes_no_advisory_id() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/osv_audit_ignores.py" in workflow
    assert "PIL.__version__" in workflow
    # The ID lives in the script, next to the version it belongs to; a copy in
    # the workflow is the one that would survive the fix.
    for advisory in UNPATCHED:
        assert advisory not in workflow
