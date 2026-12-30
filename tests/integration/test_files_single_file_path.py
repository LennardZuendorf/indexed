"""`index create files --path <one file>` indexes that file, and only it (#517).

The flag advertises "directory or a single file"; a single file used to exit 1
with the bare path as the whole message, because ``FilesDocumentReader`` refuses
a non-directory base on purpose (a source that *became* a file must not read as
"every document deleted"). The narrowing therefore belongs at the CLI boundary:
folder as the path, an escaped exact match on the name as the include pattern —
the two values the create flow overlays onto ``sources.files`` and the manifest's
``reader`` block replays. This net drives the real CLI end to end and pins both
halves: the collection holds the named file and not its sibling, and ``update``
keeps that scope instead of widening to the folder.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from tests.conftest import model_available
from tests.integration._v2_storage import stored_chunks

runner = CliRunner()

pytestmark = [
    pytest.mark.skipif(
        not model_available(),
        reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
    ),
]

COLLECTION = "onefile"
TARGET = "docs/note.md"
SIBLING = "docs/other.md"
# The collection's base is the file's folder, so recorded paths are relative to it.
RECORDED = "note.md"
RECORDED_SIBLING = "other.md"


def _write_corpus(root: Path) -> Path:
    docs = root / "docs"
    docs.mkdir(parents=True)
    (root / TARGET).write_text("The survey landed in April.\n")
    (root / SIBLING).write_text("An unrelated note about penguins.\n")
    return root


def _invoke(*args: str):
    return runner.invoke(
        app,
        [
            "--local",
            "--simple-output",
            "--log-level",
            "ERROR",
            *args,
        ],
    )


def _create(corpus: Path, path: str, *extra: str):
    return _invoke(
        "create",
        "files",
        "--collection",
        COLLECTION,
        "--path",
        path,
        "--local",
        "--no-cache",
        *extra,
    )


def _indexed_paths(collections_dir: Path) -> set[str]:
    """The base-relative paths the on-disk collection actually recorded."""
    _, chunks = stored_chunks(collections_dir / COLLECTION)
    return set(chunks)


def _manifest_reader(collections_dir: Path) -> dict:
    payload = json.loads((collections_dir / COLLECTION / "manifest.json").read_text())
    return payload["reader"]


def test_one_file_path_indexes_that_file(local_workspace) -> None:
    corpus = _write_corpus(local_workspace.root / "corpus")

    result = _create(corpus, str(corpus / TARGET))

    assert result.exit_code == 0, result.stdout + result.stderr
    paths = _indexed_paths(local_workspace.collections_dir)
    assert paths == {RECORDED}, paths


def test_one_file_path_records_the_scope_for_update(local_workspace) -> None:
    corpus = _write_corpus(local_workspace.root / "corpus")

    _create(corpus, str(corpus / TARGET))

    reader = _manifest_reader(local_workspace.collections_dir)
    assert reader["basePath"] == str(corpus / "docs"), reader
    assert reader["includePatterns"] == [r"note\.md"], reader


def test_update_keeps_the_one_file_scope(local_workspace) -> None:
    """A sibling that appears afterwards must not join the collection."""
    corpus = _write_corpus(local_workspace.root / "corpus")
    _create(corpus, str(corpus / TARGET))
    (corpus / "docs" / "later.md").write_text("A later note.\n")

    result = _invoke("update", COLLECTION)

    assert result.exit_code == 0, result.stdout + result.stderr
    assert _indexed_paths(local_workspace.collections_dir) == {RECORDED}


def test_directory_path_still_walks_everything(local_workspace) -> None:
    """Control: the corpus really does contain two indexable files."""
    corpus = _write_corpus(local_workspace.root / "corpus")

    result = _create(corpus, str(corpus / "docs"))

    assert result.exit_code == 0, result.stdout + result.stderr
    paths = _indexed_paths(local_workspace.collections_dir)
    assert paths == {RECORDED, RECORDED_SIBLING}, paths


def test_include_patterns_beside_one_file_are_refused(local_workspace) -> None:
    """Two ways to narrow one scope is a contradiction, not a union."""
    from indexed.config.errors import ConfigurationError

    corpus = _write_corpus(local_workspace.root / "corpus")

    result = _create(corpus, str(corpus / TARGET), "--include", r".*\.py$")

    assert isinstance(result.exception, ConfigurationError), result.exception
    assert "single file" in str(result.exception)
