"""System test: one query through a one-shot ``indexed search`` must not pay a torch import.

``indexed search`` is a one-shot process: it imports the embedding stack, runs
one forward pass over the query and exits. Importing ``sentence_transformers``
for that costs 2.4-6.4 s (torch + transformers + sklearn + accelerate) against
~0.5 s of real work, so a user typing one query waits seconds for a tenth of a
second of compute (``docs/spec/eval/search-latency-2026-12-02.md``). The ONNX
export of the same weights runs that forward pass on ``onnxruntime`` +
``tokenizers`` instead, which import in ~0.09 s together.

**Machine class this bound holds on:** the box the numbers were taken on —
arm64, 4 vCPU, 8 GB, Linux 6.12, Python 3.13, warm page cache, no competing
job. Measured there on the dogfood scope (1 075 documents / 25 226 chunks),
``indexed index search "How does an MCP request get its collection scope"
--json``, one fresh interpreter per run:

===========================  ========  ========  ========
                              run 1     run 2     run 3
===========================  ========  ========  ========
torch import (before)         5.338s    3.443s    3.673s
onnxruntime (after)           0.664s    0.549s    0.543s
===========================  ========  ========  ========

The frozen real corpus below is 5 documents instead of 1 075 and the numbers do
not move: the cold cost is the import, not the retrieval. That is also why the
1.5 s bound is safe to state — it fails the import, not a slow disk.

Two properties are pinned, the way this repo pins behaviour it cares about:

1. **wall clock** — median of three subprocess runs under
   :data:`COLD_SEARCH_BUDGET_S`. Red on the old code (3.2-3.4 s), green with the
   torch-free encoder (0.5-0.8 s), independent of corpus size.
2. **same results** — the fast payload's ranked document ids equal the ids the
   torch pipeline returns for the same query on the same index. A faster encoder
   that ranks differently is a defect, not an optimisation.

The test must run the *real* CLI in a *fresh interpreter*: an in-process
``CliRunner`` search inherits an already-imported torch, which is exactly the
cost being measured.
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pytest import MonkeyPatch
from typer.testing import CliRunner

import indexed
from indexed.cli.app import app
from indexed.config import reload as reload_config
from tests.conftest import model_available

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
COLLECTION = "real-corpus-cold-budget"
QUERY = "how do I tell an abstention from a search that matched nothing"

#: Median wall clock a one-shot search may take on the machine class above.
#: The torch path measures 3.2-3.4 s on the dogfood scope, the torch-free path
#: 0.55-0.77 s; 1.5 s sits between them with room for a slower shared CI box
#: and still cannot be reached while a torch import is in the path.
COLD_SEARCH_BUDGET_S = 1.5

#: Runs are averaged so one noisy scheduling hiccup does not fail the net.
COLD_SEARCH_RUNS = 3


def _console_script() -> Path | None:
    """The installed ``indexed`` entry point for a fresh interpreter."""
    candidate = Path(sys.executable).with_name("indexed")
    if candidate.is_file():
        return candidate
    found = shutil.which("indexed")
    return Path(found) if found else None


def _search_subprocess(script: Path, cwd: Path, env: dict[str, str]) -> dict:
    """Run one search in its own interpreter and return the parsed payload."""
    result = subprocess.run(
        [str(script), "--log-level", "ERROR", "search", QUERY, "--json"],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def cold_scope(tmp_path_factory: pytest.TempPathFactory):
    """An isolated store over the frozen corpus, plus the env a subprocess needs."""
    script = _console_script()
    if script is None:
        pytest.skip("no `indexed` console script next to this interpreter")

    real_hf_home = Path(
        os.environ.get("HF_HOME")
        or Path(os.environ.get("HOME", "~")).expanduser() / ".cache" / "huggingface"
    )
    tmp_path = tmp_path_factory.mktemp("cold-search-budget")
    home = tmp_path / "home"
    home.mkdir()

    patch = MonkeyPatch()
    patch.setattr(Path, "home", lambda: home)
    patch.setenv("HOME", str(home))
    patch.setenv("HF_HOME", str(real_hf_home))
    patch.setenv(
        "SENTENCE_TRANSFORMERS_HOME",
        os.environ.get("SENTENCE_TRANSFORMERS_HOME") or str(real_hf_home / "hub"),
    )
    patch.setenv("HF_HUB_OFFLINE", "1")
    patch.setenv("TQDM_DISABLE", "1")
    # The measured subprocess must run this checkout's code, not the shared
    # environment's editable install of the main checkout.
    src_root = Path(indexed.__file__).resolve().parents[1]
    patch.setenv("PYTHONPATH", str(src_root))
    reload_config()

    try:
        created = CliRunner().invoke(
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
            f'version = 1\n\n[collections]\nuse = ["{COLLECTION}"]\n',
            encoding="utf-8",
        )
        patch.chdir(repo)
        yield script, repo, dict(os.environ)
    finally:
        patch.undo()
        reload_config()


def _torch_payload(monkeypatch: pytest.MonkeyPatch) -> dict:
    """What the same query returns when the torch pipeline does the embedding."""
    from indexed.core.v1.engine.indexes.embeddings import model_manager, onnx_encoder

    monkeypatch.setattr(onnx_encoder, "find_onnx_snapshot", lambda snapshot: None)
    model_manager.load_model.cache_clear()
    result = CliRunner().invoke(
        app, ["--log-level", "ERROR", "search", QUERY, "--json"]
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_one_shot_search_stays_within_the_cold_budget(
    cold_scope, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, repo, env = cold_scope

    expected = _torch_payload(monkeypatch)
    assert expected["documents"], "the frozen corpus must answer the query"

    payloads: list[dict] = []
    elapsed: list[float] = []
    for _ in range(COLD_SEARCH_RUNS):
        started = time.perf_counter()
        payloads.append(_search_subprocess(script, repo, env))
        elapsed.append(time.perf_counter() - started)

    median = statistics.median(elapsed)
    assert median < COLD_SEARCH_BUDGET_S, (
        f"a one-shot search takes {median:.2f}s on one query "
        f"(runs: {', '.join(f'{run:.2f}s' for run in elapsed)}), over the "
        f"{COLD_SEARCH_BUDGET_S}s budget. The embedding import is back in the "
        "cold path — check that the model snapshot carries onnx/model.onnx "
        "(`indexed init` fetches it) and that load_model() returns the "
        "onnxruntime encoder."
    )

    def ranked(payload: dict) -> list[str]:
        return [str(doc.get("id") or doc.get("path")) for doc in payload["documents"]]

    for payload in payloads:
        assert ranked(payload) == ranked(expected), (
            "the torch-free encoder ranks differently from the torch pipeline: "
            f"{ranked(payload)[:5]} != {ranked(expected)[:5]}"
        )
