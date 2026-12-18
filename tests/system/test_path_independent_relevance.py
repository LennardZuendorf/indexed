"""Both v2 ranking modes preserve relevance across absolute path depths."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from tests.conftest import model_available

runner = CliRunner()

pytestmark = [
    pytest.mark.skipif(
        not model_available(),
        reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
    ),
]

NEEDLE = (
    "The penguin migration survey recorded record numbers along the "
    "Antarctic coastline this austral summer.\n"
)
DISTRACTORS = {
    "alpha.txt": "Semantic search finds documents by meaning rather than keywords.\n",
    "beta.txt": "Vector indexing and embeddings power modern retrieval systems.\n",
}
QUERY = "penguin migration survey along the Antarctic coastline"


def _write_corpus(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "late.txt").write_text(NEEDLE)
    for name, text in DISTRACTORS.items():
        (root / name).write_text(text)
    return root


def _run(*args: str):
    return runner.invoke(
        app, ["--local", "--simple-output", "--log-level", "ERROR", *args]
    )


def _create(collection: str, corpus: Path) -> None:
    created = _run(
        "create",
        "files",
        "--collection",
        collection,
        "--path",
        str(corpus),
        "--local",
        "--no-cache",
    )
    assert created.exit_code == 0, created.stdout + created.stderr


def _search(collection: str, *extra: str) -> dict:
    result = _run(
        "search",
        QUERY,
        "--collection",
        collection,
        "--limit",
        "5",
        *extra,
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _search_for(
    collection: str, query: str, *extra: str
) -> dict:
    result = _run(
        "search",
        query,
        "--collection",
        collection,
        "--limit",
        "5",
        *extra,
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("ranking", ["dense", "hybrid"])
def test_same_content_scores_the_same_at_any_directory_depth(
    local_workspace, monkeypatch, ranking: str
) -> None:
    monkeypatch.setenv("INDEXED__CORE__V2__RANKING__MODE", ranking)
    # A short root in the system temp dir and a deep one under it, so the only
    # difference between the two corpora is how many characters their absolute
    # paths carry.
    root = Path(tempfile.mkdtemp(dir="/tmp", prefix="ixd-"))
    try:
        short_corpus = _write_corpus(root / "c")
        # A deep, realistic temp tree: its path carries words ("pytest",
        # "searchable") that a short synthetic path does not, so a vector built
        # from "path + content" is pulled away from the query's meaning.
        deep_corpus = _write_corpus(
            root
            / "pytest-of-agent"
            / "pytest-0"
            / "test_some_live_edit_becomes_searchable_again0"
            / "some"
            / "deep"
            / "directory"
            / "tree"
            / "for"
            / "a"
            / "corpus"
            / "annual"
            / "reports"
            / "archive"
        )
        assert len(str(deep_corpus)) - len(str(short_corpus)) > 60, (
            "fixture must exercise a materially longer path"
        )

        short_coll = f"{ranking}-short-path"
        deep_coll = f"{ranking}-deep-path"
        _create(short_coll, short_corpus)
        _create(deep_coll, deep_corpus)

        # Measure with the floor off (it would otherwise abstain on both and
        # hide the number this net is about), then check the shipped default.
        short_hit = _search(short_coll, "--min-relevance", "0")
        deep_hit = _search(deep_coll, "--min-relevance", "0")

        assert short_hit["documents"], "short-path search returned nothing"
        assert deep_hit["documents"], "deep-path search returned nothing"
        assert short_hit["documents"][0]["id"].endswith("late.txt")
        assert deep_hit["documents"][0]["id"].endswith("late.txt")

        short_relevance = short_hit["documents"][0]["hits"][0]["relevance"]
        deep_relevance = deep_hit["documents"][0]["hits"][0]["relevance"]
        assert abs(short_relevance - deep_relevance) <= 0.05, (
            "relevance still moves with directory depth: "
            f"short={short_relevance} deep={deep_relevance}"
        )

        # ...and at the shipped floor a literal match is not abstained on, in
        # either directory, because its relevance no longer depends on depth.
        for collection in (short_coll, deep_coll):
            shipped = _search(collection)
            assert shipped["documents"], f"{collection} abstained on a literal match"
            assert shipped["documents"][0]["id"].endswith("late.txt")
            assert shipped.get("abstained") is False

        # The payload still says where the hit sits: the embedder lost the path,
        # the consumer did not.
        document = deep_hit["documents"][0]
        assert document["path"] == str((deep_corpus / "late.txt").resolve())
        assert str(deep_corpus.resolve()) in document["hits"][0]["text"]

        # Filename search still works: the relative-path chunk is embedded
        # unchanged, because a filename IS the content of that chunk.
        by_name = _search_for(
            deep_coll, "late.txt", "--min-relevance", "0"
        )
        assert by_name["documents"][0]["id"].endswith("late.txt")
    finally:
        shutil.rmtree(root, ignore_errors=True)
