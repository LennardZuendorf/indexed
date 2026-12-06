"""The Claude plugin manifest must not report a version behind the wheel.

`.claude-plugin/plugin.json` is a static file Claude Code reads when the plugin
is installed from this repo, so it cannot take its version from the git tag the
way `pyproject.toml` does (hatch-vcs, at build time). The next best thing is a
check that fails the moment the two disagree: a plugin that reports 0.1.0 while
the wheel is 0.2.0 is a support question waiting to happen.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from indexed.utils.version import installed_version

PLUGIN_MANIFEST = Path(__file__).resolve().parents[3] / ".claude-plugin" / "plugin.json"


def _base_version(version: str) -> str:
    """`0.2.0.post3+gabc` → `0.2.0`: the release the running tree descends from."""
    match = re.match(r"\d+\.\d+\.\d+", version)
    assert match is not None, f"unexpected distribution version {version!r}"
    return match.group(0)


def test_plugin_manifest_reports_the_package_version():
    version = installed_version()
    if version == "unknown":  # pragma: no cover - bare source checkout
        pytest.skip("no installed distribution metadata to compare against")

    manifest = json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))

    assert manifest["version"] == _base_version(version), (
        "`.claude-plugin/plugin.json` is behind the wheel: bump its `version` "
        "in the same change that cuts the release"
    )


def test_plugin_manifest_points_at_files_that_exist():
    """A manifest naming a missing payload installs a plugin with no tools."""
    manifest = json.loads(PLUGIN_MANIFEST.read_text(encoding="utf-8"))
    root = PLUGIN_MANIFEST.parent
    for key in ("skills", "hooks", "mcpServers"):
        if key not in manifest:
            continue
        target = (root / manifest[key]).resolve()
        assert target.exists(), f"{key} -> {manifest[key]} does not exist"
