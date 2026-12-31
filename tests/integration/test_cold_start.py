"""System test: a cold CLI search is one process, and must not pay for torch.

Why this net exists: `indexed search` runs as a single short-lived process, so
whatever the embedding backend imports *is* the perceived latency of the
product. The whole suite otherwise searches in-process, where the first call
pays the import and every later call looks fast — which is exactly how a 3.7 s
first search stayed behind a green board (card t_8435cd02).

The measurement is therefore a **fresh subprocess** with a warm page cache:
wall clock from the parent (includes interpreter start) and the child's own
`sys.modules`, so the assertion names the cause and not just the symptom.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from tests.conftest import model_available

pytestmark = [
    pytest.mark.skipif(
        not model_available(),
        reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
    ),
    pytest.mark.usefixtures("no_relevance_floor"),
]

runner = CliRunner()

COLLECTION = "cold-start-net"
QUERY = "penguin migration survey along the Antarctic coastline"

# The no-torch assertion is the durable net; this wall clock is the backstop
# against "torch is gone but the path still takes five seconds". Measured on a
# loaded box: 3.7-16.4 s before the change, 1.1-1.8 s after (v2 CLI search).
# The page cache is warmed by an unmeasured first run, as the card requires.
WALL_CLOCK_BUDGET_S = 3.0

# Runs one real CLI search in a fresh interpreter and reports what it imported.
_CHILD = textwrap.dedent(
    """
    import json
    import sys
    import time

    query, collection = sys.argv[1], sys.argv[2]
    sys.argv = [
        "indexed", "--local", "--simple-output", "--log-level", "ERROR",
        "search", query, "--collection", collection, "--limit", "5",
    ]

    started = time.perf_counter()
    from indexed.cli.app import app

    exit_code = 0
    try:
        app()
    except SystemExit as exc:
        exit_code = exc.code or 0
    elapsed = time.perf_counter() - started

    print("COLD_START_REPORT:" + json.dumps({
        "elapsed": elapsed,
        "exit": exit_code,
        "torch": "torch" in sys.modules,
        "sentence_transformers": "sentence_transformers" in sys.modules,
        "onnxruntime": "onnxruntime" in sys.modules,
    }), file=sys.stderr)
    """
)


def _create_collection(corpus: Path) -> None:
    created = runner.invoke(
        app,
        [
            "--engine",
            "v2",
            "--local",
            "--log-level",
            "ERROR",
            "create",
            "files",
            "--collection",
            COLLECTION,
            "--path",
            str(corpus),
            "--local",
            "--no-cache",
        ],
    )
    assert created.exit_code == 0, created.stdout + created.stderr


def test_cold_cli_search_does_not_import_torch(local_workspace, files_corpus: Path):
    """One `indexed search` in a fresh process stays off the torch stack."""
    _create_collection(files_corpus)

    env = dict(os.environ)
    env["TQDM_DISABLE"] = "1"
    # Collection creation has populated the cache. Measure local search without
    # a Hub request even when the parent test suite has network access.
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    # Import the source under test (the worktree's, not whatever the editable
    # install happens to point at).
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")

    def run_child() -> tuple[float, dict]:
        started = time.perf_counter()
        completed = subprocess.run(
            [sys.executable, "-c", _CHILD, QUERY, COLLECTION],
            cwd=os.getcwd(),
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        wall_clock = time.perf_counter() - started
        assert completed.returncode == 0, completed.stderr[-4000:]
        report_line = next(
            line
            for line in completed.stderr.splitlines()
            if line.startswith("COLD_START_REPORT:")
        )
        child = json.loads(report_line.removeprefix("COLD_START_REPORT:"))
        assert child["exit"] == 0, completed.stdout[-4000:]

        # The search really ran (a known hit), so this is not a fast failure.
        payload = json.loads(completed.stdout)
        assert payload["documents"], "expected at least one search hit"
        return wall_clock, child

    # Warm the page cache first, as the card specifies — the measurement is the
    # *load* of the code, not the first touch of its bytes on disk.
    run_child()
    wall_clock, child = run_child()
    print(
        f"cold CLI search: {wall_clock * 1000:.0f} ms, "
        f"torch={child['torch']}, onnxruntime={child['onnxruntime']}"
    )

    assert not child["torch"], (
        "a cold CLI search imported torch via "
        f"{'sentence_transformers' if child['sentence_transformers'] else 'another path'}; "
        f"wall clock {wall_clock * 1000:.0f} ms"
    )
    assert wall_clock < WALL_CLOCK_BUDGET_S, (
        f"cold CLI search took {wall_clock * 1000:.0f} ms "
        f"(budget {WALL_CLOCK_BUDGET_S * 1000:.0f} ms)"
    )
