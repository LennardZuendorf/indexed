"""The bundled PreToolUse hook may only add context — never decide permissions.

`.claude/hooks/suggest-mcp.sh` is the hook the plugin manifest registers, so it
runs before every Grep/Glob a plugin user makes. It once answered
`permissionDecision: "allow"`, which auto-approved any search the user's settings
would have prompted for (including one outside the project), and under `allow`
the `permissionDecisionReason` it carried only reached the debug log — so the
reminder it exists to deliver never arrived. Nothing executed the script, so no
gate noticed.

These tests run the real script the way Claude Code does (JSON on stdin) and pin
the documented contract: exit 0, valid JSON, `PreToolUse`, `additionalContext`
only. One case runs it with a PATH holding `cat` and nothing else, which is the
common machine without jq.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
HOOK = REPO_ROOT / ".claude" / "hooks" / "suggest-mcp.sh"


def _context_only(stdout: str) -> dict[str, str]:
    document = json.loads(stdout)
    output = document["hookSpecificOutput"]
    assert set(output) == {"hookEventName", "additionalContext"}, (
        "the hook may add context but must not decide permissions; "
        '`permissionDecision: "allow"` here auto-approves the tool call, and a '
        f"reason string under it is only logged, never shown. Emitted: {sorted(output)}"
    )
    assert output["hookEventName"] == "PreToolUse"
    assert "mcp__indexed__search" in output["additionalContext"]
    return output


def test_hook_ships_no_permission_decision():
    result = subprocess.run(
        [str(HOOK)],
        input='{"tool_name": "Grep"}',
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, f"hook failed: {result.stderr}"
    output = _context_only(result.stdout)
    assert "Grep" in output["additionalContext"], (
        "the reminder no longer names the tool Claude reached for"
    )


def test_hook_does_not_require_jq():
    """A machine without jq must still get a well-formed payload."""
    cat = shutil.which("cat")
    bash = shutil.which("bash")
    assert cat is not None, "no `cat` on PATH"
    assert bash is not None, "no `bash` on PATH"
    if shutil.which("jq", path=os.environ.get("PATH", os.defpath)) is None:
        pytest.skip("this machine has no jq, so the no-jq case is the only one")

    bindir = Path(os.environ.get("TMPDIR", "/tmp")) / f"hook-nopath-{os.getpid()}"
    bindir.mkdir(exist_ok=True)
    try:
        (bindir / "cat").symlink_to(cat)
        # `bash` is invoked by absolute path, so an empty PATH only hides jq —
        # which is exactly the case under test.
        result = subprocess.run(
            [bash, str(HOOK)],
            input='{"tool_name": "Glob"}',
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": str(bindir)},
            timeout=30,
            check=False,
        )
    finally:
        shutil.rmtree(bindir, ignore_errors=True)

    assert result.returncode == 0, f"hook failed without jq: {result.stderr}"
    output = _context_only(result.stdout)
    assert "Glob" in output["additionalContext"]
