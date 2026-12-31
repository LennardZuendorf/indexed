"""`index update` must re-chunk a collection built by an older chunker.

A chunking change is invisible to change tracking: the files' bytes, mtimes and
git status are all untouched, so an update scoped to "changed files" replays the
chunks the OLD chunker produced — forever. That is how #422's fix (a comment
separator is not its own chunk) failed to reach the dogfood store: `index
update code` reported "Documents 875 → 875 (no change)" and the banner chunk
survived.

The pipeline stamps its chunker generation into the change-tracker state. A
collection whose stamp disagrees (or is absent, i.e. built before the stamp
existed) is read in full exactly once, then change tracking resumes.

Red before the stamp, both ways: the sentinel chunk emitted by the "old"
chunker is still there after `index update`, and the second update re-reads the
tree again (no stamp to compare against).
"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.parsing import ParsedChunk
from indexed.parsing.version import CHUNKER_VERSION
from tests.integration._v2_storage import stored_chunks

runner = CliRunner()

COLLECTION = "chunker-bump"
SENTINEL = "SENTINEL-FROM-THE-OLD-CHUNKER"
SOURCE = "module.py"


def _invoke(*args: str):
    return runner.invoke(
        app, ["--local", "--simple-output", "--log-level", "ERROR", *args]
    )


def _corpus(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / SOURCE).write_text(
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8",
    )
    return root


def _chunk_texts(collections_dir: Path) -> list[str]:
    _, chunks = stored_chunks(collections_dir / COLLECTION)
    return chunks[SOURCE]


def _state(collections_dir: Path) -> dict:
    return json.loads(
        (collections_dir / COLLECTION / "state.json").read_text(encoding="utf-8")
    )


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


def test_update_rechunks_a_collection_built_by_an_older_chunker(
    tmp_path, local_workspace, stub_v2_embedding, monkeypatch
):
    corpus = _corpus(tmp_path / "corpus")

    # Build the collection with a chunker that emits one extra chunk — the
    # stand-in for "a chunker older than the code running now".
    from indexed.parsing.code_chunker import CodeChunker

    real_chunk_file = CodeChunker.chunk_file

    def old_chunk_file(self, path, **kwargs):
        return list(real_chunk_file(self, path, **kwargs)) + [
            ParsedChunk(text=SENTINEL, contextualized_text=SENTINEL)
        ]

    monkeypatch.setattr(CodeChunker, "chunk_file", old_chunk_file)
    created = _create(corpus)
    assert created.exit_code == 0, created.stdout + created.stderr
    assert any(
        SENTINEL in text for text in _chunk_texts(local_workspace.collections_dir)
    )

    # The collection now predates this build: its state carries no stamp, and
    # the file itself is untouched (so change tracking sees nothing to do).
    monkeypatch.setattr(CodeChunker, "chunk_file", real_chunk_file)
    state_path = local_workspace.collections_dir / COLLECTION / "state.json"
    state = _state(local_workspace.collections_dir)
    state.pop("chunker_version", None)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    updated = _invoke("index", "update", COLLECTION)
    assert updated.exit_code == 0, updated.stdout + updated.stderr

    assert not any(
        SENTINEL in text for text in _chunk_texts(local_workspace.collections_dir)
    )
    assert _state(local_workspace.collections_dir)["chunker_version"] == CHUNKER_VERSION


def test_a_healed_collection_goes_back_to_incremental(
    tmp_path, local_workspace, stub_v2_embedding, monkeypatch
):
    """The heal must not turn every later update into a full re-embed."""
    corpus = _corpus(tmp_path / "corpus")
    created = _create(corpus)
    assert created.exit_code == 0, created.stdout + created.stderr

    state_path = local_workspace.collections_dir / COLLECTION / "state.json"
    state = _state(local_workspace.collections_dir)
    state["chunker_version"] = 0  # built by another generation
    state_path.write_text(json.dumps(state), encoding="utf-8")

    healed = _invoke("index", "update", COLLECTION)
    assert healed.exit_code == 0, healed.stdout + healed.stderr
    assert _state(local_workspace.collections_dir)["chunker_version"] == CHUNKER_VERSION

    # Now that the stamps agree and the file is untouched, nothing is parsed.
    from indexed.parsing.code_chunker import CodeChunker

    parses: list[str] = []
    real_chunk_file = CodeChunker.chunk_file

    def counting_chunk_file(self, path, **kwargs):
        parses.append(str(path))
        return real_chunk_file(self, path, **kwargs)

    monkeypatch.setattr(CodeChunker, "chunk_file", counting_chunk_file)
    second = _invoke("index", "update", COLLECTION)
    assert second.exit_code == 0, second.stdout + second.stderr

    assert parses == []
