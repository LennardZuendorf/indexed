"""System test: a second search in one process must not reload the index.

A sub-session searching the real dogfood scope (wiki + issues + this repo's
source, 1 075 documents / 25 226 chunks) reported **75.2 s** for one
``indexed index search`` against a published 161 ms p50. It does not reproduce
on an idle process: measured on this box the same command is 3.4-3.9 s cold on a
quiet box, 13-16 s cold under a concurrent ``index update``, and 0.04-0.08 s for
a second search in the same process. The 75 s reading overlapped a concurrent
``indexed index update code`` that had been running for 80+ s — cold start is
mostly ``import sentence_transformers`` (2.4 s of a 3.0 s run quiet, 6.4 s of
7.3 s at load 11), so a CPU- and cache-starved box stretches a one-off cost into
a timeout.

What the measurement did expose is the mechanism by which a fast search becomes
a batch job: ``engine.search`` routed to the functional wrapper, which built a
**new ``SearchService`` per call** (``search_service.py::search``). The service's
``_searcher_cache`` is the only real cache in the search path — a
``DocumentCollectionSearcher`` holding an mmapped FAISS index and a parsed
document mapping — so it was created and thrown away inside a single query.
Every search re-ran ``faiss.read_index`` and re-parsed
``index_document_mapping.json`` for every collection in scope. On the dogfood
scope that is 3 index reads per query: tens of milliseconds hidden by the OS
page cache at 25k chunks, but linear in corpus size, and the MCP server answers
*many* queries from one process.

Measured on this box, dogfood scope, one process, same query, through the CLI
(``indexed --log-level ERROR search --json`` twice in one interpreter):

=========================  ========  ========  ========  ========
                            call 1    call 2    call 3    FAISS reads
=========================  ========  ========  ========  ========
before (per-call service)   2.722s    0.083s    0.079s    3 per call
after  (process service)    2.566s    0.052s    0.052s    3 in total
=========================  ========  ========  ========  ========

What this net pins, on the frozen real corpus the repo already ships
(``tests/fixtures/abstention-floor-corpus/``, copied verbatim from tracked
files — no corpus is authored here):

1. **the second search performs no further FAISS index reads** — the assertion
   that is red on the old code (2 reads for 2 searches, not 1) and is
   independent of machine speed, corpus size and page-cache temperature;
2. a second search stays under 2 s, the coarse guard that it never becomes a
   batch job again — loose enough for shared CI, tight enough that a reload of
   the whole scope cannot hide inside it.

The wall-clock bound alone would not have caught this (a 5-document corpus hides
the reload), which is why the read count carries the test. It also does not
claim to fix the 75 s: that was cold start under load, and every one-shot CLI
invocation still pays it (see ``docs/spec/eval/m2-ranking.md``).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.config import reload as reload_config
from indexed.core.v1.engine.persisters.disk_persister import DiskPersister
from indexed.core.v1.engine.services import search_service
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
    """A v1 files collection over the frozen real corpus, searched via the CLI."""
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
    reset = getattr(search_service, "_reset_service_cache", None)
    if reset is not None:
        reset()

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
        reset = getattr(search_service, "_reset_service_cache", None)
        if reset is not None:
            reset()
        reload_config()


def _search() -> dict:
    result = runner.invoke(app, ["--log-level", "ERROR", "search", QUERY, "--json"])
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_second_search_in_the_same_process_reuses_the_loaded_index(
    indexed_scope: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on the old code: two searches used to read the index twice."""
    reads: list[tuple] = []
    real_read_faiss_index = DiskPersister.read_faiss_index

    def counting_read_faiss_index(self, file_path, mmap=True):  # noqa: ANN001
        reads.append((file_path,))
        return real_read_faiss_index(self, file_path, mmap=mmap)

    monkeypatch.setattr(DiskPersister, "read_faiss_index", counting_read_faiss_index)

    first_payload = _search()
    reads_after_first = len(reads)
    assert reads_after_first > 0, "the first search must load the index from disk"
    assert first_payload["documents"], "the query must match the frozen corpus"

    started = time.perf_counter()
    second_payload = _search()
    elapsed = time.perf_counter() - started

    assert second_payload["documents"], "the second search must answer as the first did"
    assert len(reads) == reads_after_first, (
        "the second search re-read the FAISS index from disk: the searcher cache "
        f"did not survive the call ({len(reads)} reads for 2 searches, "
        f"{reads_after_first} after the first)"
    )
    assert elapsed < SECOND_SEARCH_BUDGET_S, (
        f"a warm search took {elapsed:.2f}s, over the {SECOND_SEARCH_BUDGET_S}s "
        "budget: search is behaving like a batch job"
    )
