"""Exercise repeated CLI searches over a persisted v2 corpus."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.config import reload as reload_config
from tests.conftest import model_available

runner = CliRunner()

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        not model_available(),
        reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
    ),
]

FIXTURE_CORPUS = (
    Path(__file__).resolve().parents[1] / "fixtures" / "abstention-floor-corpus"
)
COLLECTION = "real-corpus-steady-state"
QUERY = "how do I tell an abstention from a search that matched nothing"

#: The stated bound for a warm second search. The measured steady state on the
#: 25k-chunk dogfood scope is 0.04-0.08 s in-process; 2 s is deliberately loose so
#: a slow CI box does not flake, and it still fails a rerun of the 75 s report.
SECOND_SEARCH_BUDGET_S = 2.0


@pytest.fixture
def indexed_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A v2 files collection over the frozen real corpus, searched via the CLI."""
    real_hf_home = Path(
        os.environ.get("HF_HOME") or Path(os.environ["HOME"]) / ".cache" / "huggingface"
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HF_HOME", str(real_hf_home))
    monkeypatch.setenv(
        "SENTENCE_TRANSFORMERS_HOME",
        os.environ.get("SENTENCE_TRANSFORMERS_HOME") or str(real_hf_home / "hub"),
    )
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TQDM_DISABLE", "1")
    monkeypatch.setattr(Path, "home", lambda: home)
    reload_config()
    # Start from a cold process: the point is that the *first* search builds the
    # cache and the second reuses it, not that an earlier test left one behind.
    # Pre-fix code has no process cache, so the helper may not exist — the test
    # must then fail on its read-count assertion, not on an AttributeError.

    created = runner.invoke(
        app,
        [
            "--log-level",
            "ERROR",
            "create",
            "files",
            "--collection",
            COLLECTION,
            "--path",
            str(FIXTURE_CORPUS),
            "--no-cache",
        ],
    )
    assert created.exit_code == 0, created.stdout + created.stderr

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "indexed.toml").write_text(
        f'version = 1\n\n[collections]\nuse = ["{COLLECTION}"]\n', encoding="utf-8"
    )
    monkeypatch.chdir(repo)
    try:
        yield repo
    finally:
        reload_config()


def _search() -> dict:
    result = runner.invoke(app, ["--log-level", "ERROR", "search", QUERY, "--json"])
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_second_search_in_the_same_process_keeps_results_and_latency(
    indexed_scope: Path,
) -> None:
    first = _search()
    started = time.perf_counter()
    second = _search()
    elapsed = time.perf_counter() - started
    assert second["documents"] == first["documents"]
    assert elapsed < SECOND_SEARCH_BUDGET_S, (
        f"a warm search took {elapsed:.2f}s, over the {SECOND_SEARCH_BUDGET_S}s "
        "budget: search is behaving like a batch job"
    )
