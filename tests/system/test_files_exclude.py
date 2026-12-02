"""`index create files --exclude` must prune the tree, not just be accepted.

The flag was accepted on the command line, overlaid onto
``sources.files.exclude_patterns`` and then dropped: ``FileSystemConfig`` had no
such field, so the collection indexed the identical tree with and without it --
silently, with no warning. This net drives the real CLI end to end (overlay ->
config -> connector -> reader -> on-disk collection) over a corpus containing a
subtree the operator asked to drop, and pins the reader-block key the spec
records (``excludePatterns``, see tech/connectors/connectors-files-reader-block).
"""

from __future__ import annotations

import json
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

COLLECTION = "excluded"
# A directory named with a trailing slash: the form an operator reaches for.
PRUNED = r"\.worktrees/"
PRUNED_FILE = ".worktrees/wt-1/copy.txt"
KEPT_FILE = "src/note.txt"


def _write_corpus(root: Path) -> Path:
    (root / "src").mkdir(parents=True)
    (root / KEPT_FILE).write_text("Kept note: the survey landed in April.\n")
    pruned = root / PRUNED_FILE
    pruned.parent.mkdir(parents=True)
    pruned.write_text("Pruned copy: the survey landed in April.\n")
    return root


def _create(corpus: Path, *extra: str) -> None:
    result = runner.invoke(
        app,
        [
            "--local",
            "--simple-output",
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
            *extra,
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr


def _indexed_paths(collections_dir: Path) -> set[str]:
    """The base-relative paths the on-disk collection actually recorded."""
    collection = collections_dir / COLLECTION
    documents_dir = collection / "documents"
    if documents_dir.is_dir():
        # v1 mirrors the tree: documents/<relative path>.json
        return {
            str(path.relative_to(documents_dir).with_suffix(""))
            for path in documents_dir.rglob("*.json")
        }
    # v2 layout: one documents.json for the whole collection
    return {
        str(doc.get("path") or "")
        for doc in json.loads((collection / "documents.json").read_text())
    }


def _manifest_reader(collections_dir: Path) -> dict:
    payload = json.loads((collections_dir / COLLECTION / "manifest.json").read_text())
    return payload["reader"]


def test_exclude_drops_the_subtree(local_workspace) -> None:
    corpus = _write_corpus(local_workspace.root / "corpus")

    _create(corpus, "--exclude", PRUNED)

    paths = _indexed_paths(local_workspace.collections_dir)
    assert any(KEPT_FILE in path for path in paths), paths
    assert not any(".worktrees" in path for path in paths), paths


def test_exclude_is_persisted_for_update(local_workspace) -> None:
    corpus = _write_corpus(local_workspace.root / "corpus")

    _create(corpus, "--exclude", PRUNED)

    reader = _manifest_reader(local_workspace.collections_dir)
    assert reader["excludePatterns"] == [PRUNED], reader


def test_without_exclude_the_subtree_is_indexed(local_workspace) -> None:
    """Control: the corpus really does contain two indexable files."""
    corpus = _write_corpus(local_workspace.root / "corpus")

    _create(corpus)

    paths = _indexed_paths(local_workspace.collections_dir)
    assert any(KEPT_FILE in path for path in paths), paths
    assert any(PRUNED_FILE in path for path in paths), paths


def test_update_keeps_honouring_the_exclusion(local_workspace) -> None:
    """`update` replays the persisted exclusion -- it must not revert to an open scan."""
    corpus = _write_corpus(local_workspace.root / "corpus")
    _create(corpus, "--exclude", PRUNED)

    added = corpus / ".worktrees" / "wt-2" / "later.txt"
    added.parent.mkdir(parents=True)
    added.write_text("A second worktree appeared after create.\n")
    (corpus / "src" / "later.txt").write_text("A new kept note.\n")

    result = runner.invoke(
        app,
        [
            "--local",
            "--simple-output",
            "--log-level",
            "ERROR",
            "update",
            COLLECTION,
        ],
    )
    assert result.exit_code == 0, result.stdout + result.stderr

    paths = _indexed_paths(local_workspace.collections_dir)
    assert any("src/later.txt" in path for path in paths), paths
    assert not any(".worktrees" in path for path in paths), paths
