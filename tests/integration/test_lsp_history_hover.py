"""A real hover request answers each line with its own history (knowledge-graph/9)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import run_git
from tests.integration.test_lsp_out_of_process import (
    GOLDEN_DIR,
    LspSession,
    _assert_committed,
    _close_session,
    requires_model,
)


def _commit(repo: Path, message: str, text: str) -> str:
    (repo / "pair.py").write_text(text, encoding="utf-8")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", message)
    return run_git(repo, "rev-parse", "HEAD").stdout.strip()


@requires_model
def test_adjacent_lines_return_their_own_commit(
    tmp_path: Path, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INDEXED__DEVELOPER__HISTORY", "true")
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    first = _commit(repo, "Add first value", "first = 1\n")
    second = _commit(repo, "Add second value", "first = 1\nsecond = 2\n")
    monkeypatch.chdir(repo)
    # A child process: loading the model here would leak into later tests.
    created = subprocess.run(
        [
            *(sys.executable, "-m", "indexed.cli.app", "--log-level", "ERROR"),
            *("create", "files", "--collection", "history", "--path", str(repo)),
            *("--checkout-index", "--no-cache"),
        ],
        capture_output=True,
        text=True,
    )
    assert created.returncode == 0, created.stdout + created.stderr

    answers = []
    session = LspSession(repo, local=False)
    try:
        session.request(1, "initialize", {"capabilities": {}})
        session.notify("initialized", {})
        for line in (0, 1):
            reply = session.request(
                line + 2,
                "textDocument/hover",
                {
                    "textDocument": {"uri": (repo / "pair.py").as_uri()},
                    "position": {"line": line, "character": 1},
                },
            )
            value = reply["result"]["contents"]["value"]
            answers.append(value[value.index("**This line**") :])
        # A commit the index has not seen: the gap, never the old history.
        _commit(repo, "Change second value", "first = 1\nsecond = 3\n")
        stale = session.request(
            4,
            "textDocument/hover",
            {
                "textDocument": {"uri": (repo / "pair.py").as_uri()},
                "position": {"line": 1, "character": 1},
            },
        )["result"]["contents"]["value"]
        _close_session(session, 5)
    finally:
        if session.process.poll() is None:
            session.process.kill()

    assert first[:7] in answers[0] and second[:7] not in answers[0]
    assert second[:7] in answers[1] and first[:7] not in answers[1]
    assert "`index_behind_checkout`" in stale and second[:7] not in stale
    shas = {first[:7]: "<first>", second[:7]: "<second>"}
    _assert_committed(
        GOLDEN_DIR / "history.json",
        [re.sub("|".join(shas), lambda m: shas[m[0]], answer) for answer in answers],
    )
