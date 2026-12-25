"""`index update` in a Git repository with no commits (#478).

Reproduced from the issue: `git init`, index, `rm gone.md`, `index update` —
the deleted document stayed searchable because the change tracker treated every
current file as added when there was no HEAD, never consulting the stored
fingerprints. These tests drive that exact sequence through the CLI and check
the collection on disk; the first commit after indexing is covered too so the
fix cannot turn into a full re-add or a dropped document.
"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from indexed.cli.app import app
from tests.conftest import run_git
from tests.integration._v2_storage import stored_chunks

runner = CliRunner()

COLLECTION = "no-commits"


def _invoke(*args: str):
    return runner.invoke(
        app, ["--local", "--simple-output", "--log-level", "ERROR", *args]
    )


def _manifest(collections_dir: Path) -> dict:
    path = collections_dir / COLLECTION / "manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _create(corpus: Path):
    return _invoke(
        "index",
        "create",
        "files",
        "--collection",
        COLLECTION,
        "--path",
        str(corpus),
        "--no-cache",
    )


def test_deleted_file_leaves_the_collection_in_a_repo_without_commits(
    tmp_path, local_workspace, stub_v2_embedding
):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    run_git(corpus, "init")
    (corpus / "gone.md").write_text("zebra migration notes", encoding="utf-8")
    (corpus / "keep.md").write_text("apple pie recipe", encoding="utf-8")

    created = _create(corpus)
    assert created.exit_code == 0, created.stdout + created.stderr
    _, chunks = stored_chunks(local_workspace.collections_dir / COLLECTION)
    assert set(chunks) == {"gone.md", "keep.md"}

    (corpus / "gone.md").unlink()
    updated = _invoke("index", "update", COLLECTION)
    assert updated.exit_code == 0, updated.stdout + updated.stderr

    manifest, chunks = stored_chunks(local_workspace.collections_dir / COLLECTION)
    assert set(chunks) == {"keep.md"}
    assert manifest.number_of_documents == 1
    assert not (corpus / "gone.md").exists()


def test_first_commit_after_indexing_keeps_documents_and_chunks_intact(
    tmp_path, local_workspace, stub_v2_embedding
):
    """Acceptance 3: the first commit must not lose or duplicate documents."""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    run_git(corpus, "init")
    (corpus / "alpha.md").write_text("alpha migration notes", encoding="utf-8")
    (corpus / "beta.md").write_text("beta pie recipe", encoding="utf-8")

    created = _create(corpus)
    assert created.exit_code == 0, created.stdout + created.stderr
    manifest_before, chunks_before = stored_chunks(
        local_workspace.collections_dir / COLLECTION
    )
    node_count_before = sum(len(texts) for texts in chunks_before.values())

    run_git(corpus, "add", ".")
    run_git(corpus, "commit", "-m", "first")

    updated = _invoke("index", "update", COLLECTION)
    assert updated.exit_code == 0, updated.stdout + updated.stderr

    manifest_after, chunks_after = stored_chunks(
        local_workspace.collections_dir / COLLECTION
    )
    assert set(chunks_after) == {"alpha.md", "beta.md"}
    assert manifest_after.number_of_documents == manifest_before.number_of_documents
    assert sum(len(texts) for texts in chunks_after.values()) == node_count_before, (
        "the first commit must not duplicate chunks"
    )
