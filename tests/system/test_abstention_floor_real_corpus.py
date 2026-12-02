"""System test: the shipped abstention floor on a **real** corpus.

The M2 golden set is synthetic — 24 hand-written documents and 27 cases — and
it was the only corpus the shipped floor was ever measured on. That is the blind
spot this net covers: on a real corpus (the dogfood scope: a Markdown wiki,
GitHub issues and this repository's own source, 1 071 documents) the frozen
``abstention_floor`` of 0.60 abstained on **ten of ten** answerable queries while
the answers sat at 0.4714-0.5931, and still admitted the one unanswerable query
that scored 0.6432. The measurement and the full distributions are in
``docs/spec/eval/abstention-floor-2026-12-02.md``.

This net runs on a frozen corpus of **real documents copied verbatim from this
repository** (``tests/fixtures/abstention-floor-corpus/``: the search-output
reference, the M2 ranking report, the M2 readiness note, the v1 search config and
the payload builder — byte-identical to the tracked files at `57d6ea5d`, the
commit that measured the band, so the relevance band is reproducible instead of
drifting with the docs). Nothing here is authored for the test, and the copies
must **not** be re-synced when those files change: the band is the measurement,
so moving the fixture moves the result. It is small on purpose: a real corpus of
five documents already reproduces the failure, and the point is the *band*, not
the corpus size.

Two things are pinned:

1. an answerable query returns its document at the **shipped default** — this is
   red on the frozen 0.60 floor and green on the measured one;
2. an unanswerable query still abstains at the shipped default, and the payload
   says how much the floor removed, so a refusal stays distinguishable from an
   absence.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.config import reload as reload_config
from indexed.core.v1.config_models import CoreV1SearchConfig
from tests.conftest import model_available

runner = CliRunner()

pytestmark = [
    pytest.mark.skipif(
        not model_available(),
        reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
    ),
]

FIXTURE_CORPUS = (
    Path(__file__).resolve().parents[1] / "fixtures" / "abstention-floor-corpus"
)
COLLECTION = "real-corpus-floor"

#: The answer is the "Abstention — nothing cleared the floor" section of the
#: search-output reference. Measured best relevance on this frozen corpus:
#: 0.5707 — below the old 0.60 floor, above the shipped one.
ANSWERABLE = "how do I tell an abstention from a search that matched nothing"
#: The frozen M2 floor, kept here as the value the product used to ship: the
#: "red" half of this net is that the same query abstains at it.
FROZEN_M2_FLOOR = 0.6
UNANSWERABLE = (
    "how do I bake sourdough bread at home",
    "what is the capital of Mongolia",
)


@pytest.fixture
def real_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A v1 files collection over the frozen real corpus, at default config."""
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
    # A developer who exported a floor override (e.g. `0` from a
    # `no_relevance_floor` experiment) would otherwise move the floor this net
    # is about; the default is the subject, so clear the environment's claim on
    # it before the config is reloaded.
    monkeypatch.delenv("INDEXED__CORE__V1__SEARCH__MIN_RELEVANCE", raising=False)
    monkeypatch.setattr(Path, "home", lambda: home)
    reload_config()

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

    # The engine is v1 (the default, and what every collection in the dogfood
    # scope uses): the frozen floor was measured on M2's hybrid v2, so a v1 net
    # is the stricter check that the product default is not engine-specific.
    # Only a v2 manifest records `version`/`engine`; a v1 one does not.
    manifest = json.loads(
        (
            home / ".indexed" / "data" / "collections" / COLLECTION / "manifest.json"
        ).read_text()
    )
    assert "engine" not in manifest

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


def _search(query: str, *extra: str) -> dict:
    result = runner.invoke(
        app, ["--log-level", "ERROR", "search", query, "--json", *extra]
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_an_answerable_query_returns_its_document_at_the_default_floor(
    real_scope: Path,
) -> None:
    """Red on the frozen 0.60 floor: the answer exists and the product said no."""
    payload = _search(ANSWERABLE)

    assert payload["abstained"] is False, (
        "the corpus contains the answer at ~0.57; the shipped floor must not "
        f"refuse it (floor {payload.get('min_relevance')})"
    )
    assert payload["min_relevance"] == CoreV1SearchConfig().min_relevance
    assert payload["documents"], "the answerable query must return its evidence"
    assert payload["documents"][0]["path"].endswith("search-output.md")
    assert payload["documents"][0]["hits"][0]["relevance"] > payload["min_relevance"]


def test_the_same_query_would_have_abstained_on_the_frozen_m2_floor(
    real_scope: Path,
) -> None:
    """The regression, stated as a measurement rather than a memory.

    Same corpus, same query, only the floor differs: the value the product used
    to ship refuses it. This is what "the constant did not transfer" means, and
    it is why the product default and the M2 harness floor are now allowed to
    differ.
    """
    payload = _search(ANSWERABLE, "--min-relevance", str(FROZEN_M2_FLOOR))

    assert payload["abstained"] is True
    assert payload["documents"] == []
    assert payload["suppressed_hits"] > 0
    assert payload["top_suppressed_relevance"] == pytest.approx(0.5707, abs=0.01)


def test_an_unanswerable_query_still_abstains_and_reports_the_cost(
    real_scope: Path,
) -> None:
    for query in UNANSWERABLE:
        payload = _search(query)

        assert payload["abstained"] is True, query
        assert payload["documents"] == [], query
        assert payload["counts"] == {"documents": 0, "hits": 0}, query
        # A refusal is not an absence: the evidence existed and the floor is
        # what removed it, by name and by count.
        assert payload["min_relevance"] == CoreV1SearchConfig().min_relevance, query
        assert payload["suppressed_hits"] > 0, query
        assert payload["suppressed_documents"] > 0, query
        assert payload["top_suppressed_relevance"] < payload["min_relevance"], query
