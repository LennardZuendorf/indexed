"""Tests for ``scripts/osv_audit_ignores.py`` — the OSV exemption for orjson 3.13.0.

Why this file exists: the four ``PYSEC-2026-4403..4406`` advisories have no
published fix, so the CI audit has to be told to ignore them. An ignore flag is
the one gate change that can hide a real finding forever if it is written as a
package-level exemption, so these tests pin the two properties that keep it
honest: it applies to **exactly** the audited version, and it expires.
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

UNPATCHED = ("PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406")


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("osv_audit_ignores", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_exemption_is_keyed_to_the_exact_audited_version() -> None:
    module = _load()
    assert module.ignores_for("3.13.0") == UNPATCHED
    # Whitespace from a shell capture is not a different version.
    assert module.ignores_for("\n3.13.0\n") == UNPATCHED
    # A package-level exemption (ignore whenever the name is orjson) would keep
    # hiding these after a fixed release, a downgrade, or a re-published wheel.
    for other in ("3.13", "3.13.0.0", "3.13.1", "3.13.0.post1", "3.14.0", "", "latest"):
        assert module.ignores_for(other) == ()


def test_script_prints_flags_only_for_the_keyed_version() -> None:
    keyed = subprocess.run(
        [sys.executable, str(SCRIPT), "3.13.0"], capture_output=True, text=True
    )
    assert keyed.returncode == 0
    assert keyed.stdout.split() == [f"--ignore-vuln={a}" for a in UNPATCHED]

    other = subprocess.run(
        [sys.executable, str(SCRIPT), "3.13.1"], capture_output=True, text=True
    )
    assert other.returncode == 0
    assert other.stdout.strip() == ""


def test_exemption_expires() -> None:
    module = _load()
    assert date.today() < module.REVIEW_BY, (
        f"The orjson exemption passed its review date ({module.REVIEW_BY}). "
        "Check whether a fixed orjson exists; if it does, bump the floor and delete "
        "the entry. If it does not, move REVIEW_BY and say why in docs/spec/lessons.md."
    )


def test_workflow_consults_the_script_and_hardcodes_no_advisory_id() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/osv_audit_ignores.py" in workflow
    # The IDs live in the script, next to the version they belong to; a copy in
    # the workflow is the one that would survive the fix.
    for advisory in UNPATCHED:
        assert advisory not in workflow
