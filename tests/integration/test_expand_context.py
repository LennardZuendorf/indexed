"""System tests: expanding a search reference into bounded context (#219).

The four acceptance contracts of the feature:

- a reference expands to a window that honours ``before``/``after`` and the
  chunk/character caps, with the caps visible in the payload;
- a reference whose anchored chunk changed under a re-index is REFUSED as stale,
  naming the collection and the reference;
- the CLI and the MCP tool return the same payload for the same reference;
- a reference into a deleted collection produces a named error, not an empty
  success.

The fixtures are real: ``seed_v2_collection`` writes a complete v1 collection on
disk (documents/, index mapping, FAISS, manifest) with no model, which is
exactly what expand reads.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from indexed.cli.knowledge.commands import expand as expand_cmd
from indexed.core.engine import expand
from indexed.core.errors import StaleReferenceError
from indexed.protocols.reference import (
    ResultReference,
    chunk_digest,
    encode_reference,
)

pytestmark = pytest.mark.indexed

runner = CliRunner()


def _chunk(index: int) -> str:
    return f"Section {index}\nThis paragraph is chunk {index} of the notes file."


CHUNKS: List[str] = [_chunk(i) for i in range(6)]


def _document(chunks: List[str], doc_id: str = "notes.md") -> dict:
    return {
        "id": doc_id,
        "url": f"file:///corpus/{doc_id}",
        "modifiedTime": "2026-01-01T00:00:00Z",
        "text": "\n\n".join(chunks),
        "chunks": [
            {
                "indexedData": text,
                "metadata": {
                    "file_path": f"/corpus/{doc_id}",
                    "headings": [f"Section {i}"],
                },
            }
            for i, text in enumerate(chunks)
        ],
    }


def _reference(token_chunk: int, text: str, *, collection: str = "docs-demo") -> str:
    return encode_reference(
        ResultReference(
            collection=collection,
            document_id="notes.md",
            chunk=token_chunk,
            digest=chunk_digest(text),
        )
    )


@pytest.fixture
def cli_context(local_workspace: Any):
    """Make the command resolve the seeded tmp store, without a real workspace."""

    def _install(collections_path: Path) -> None:
        def _context(*_args: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(
                collections_path=collections_path,
                mode="global",
                config_service=None,
                workspace=None,
                selection=None,
                warnings=[],
            )

        patcher = patch(
            "indexed.cli.composition.resolve_collections_context", side_effect=_context
        )
        patcher.start()
        return patcher

    return _install


# --- R1/R2/R3: bounded window -------------------------------------------------


def test_expand_returns_bounded_context_around_the_reference(
    local_workspace: Any, seed_v2_collection: Any
) -> None:
    seed_v2_collection(
        local_workspace.collections_dir, "docs-demo", documents=[_document(CHUNKS)]
    )
    reference = _reference(3, CHUNKS[3])

    payload = expand(
        reference,
        before=1,
        after=1,
        collections_path=str(local_workspace.collections_dir),
    )

    assert payload["schema"] == "indexed.expand/1"
    assert payload["reference"] == {
        "collection": "docs-demo",
        "document_id": "notes.md",
        "chunk": 3,
        "digest": chunk_digest(CHUNKS[3]),
    }
    # The anchor and exactly one neighbour each side, in document order.
    assert [chunk["chunk"] for chunk in payload["chunks"]] == [2, 3, 4]
    assert [chunk["role"] for chunk in payload["chunks"]] == [
        "before",
        "match",
        "after",
    ]
    assert payload["chunks"][1]["text"] == CHUNKS[3]
    assert payload["anchor"] == {
        "chunk": 3,
        "digest": chunk_digest(CHUNKS[3]),
        "returned": True,
    }
    assert payload["window"] == {
        "first_chunk": 2,
        "last_chunk": 4,
        "returned_chunks": 3,
        "requested_before": 1,
        "requested_after": 1,
        "chunks_omitted": 0,
    }
    assert payload["truncated"] == {"chunks": False, "chars": False}
    assert payload["document"]["id"] == "notes.md"
    assert payload["document"]["collection"] == "docs-demo"
    assert payload["document"]["chunk_count"] == len(CHUNKS)
    # Every returned chunk states where it sits, from the same locator
    # normaliser the search payload uses.
    assert all(chunk["locator"]["kind"] == "headings" for chunk in payload["chunks"])


def test_the_chunk_cap_is_visible_and_trims_the_far_ends(
    local_workspace: Any, seed_v2_collection: Any
) -> None:
    seed_v2_collection(
        local_workspace.collections_dir, "docs-demo", documents=[_document(CHUNKS)]
    )

    payload = expand(
        _reference(3, CHUNKS[3]),
        before=5,
        after=5,
        max_chunks=3,
        collections_path=str(local_workspace.collections_dir),
    )

    assert payload["limits"] == {"max_chunks": 3, "max_chars": 12000}
    # Nearest-first: the anchor, then the chunk after it, then the chunk before.
    assert [chunk["chunk"] for chunk in payload["chunks"]] == [2, 3, 4]
    assert payload["truncated"]["chunks"] is True
    assert payload["window"]["returned_chunks"] == 3
    assert payload["window"]["requested_before"] == 5
    assert payload["window"]["requested_after"] == 5
    # The document has chunks 0..5, so the request would have included six.
    assert payload["window"]["chunks_omitted"] == 3


def test_the_character_cap_is_visible_and_never_truncates_the_anchor(
    local_workspace: Any, seed_v2_collection: Any
) -> None:
    seed_v2_collection(
        local_workspace.collections_dir, "docs-demo", documents=[_document(CHUNKS)]
    )
    budget = len(CHUNKS[3]) + len(CHUNKS[4])

    payload = expand(
        _reference(3, CHUNKS[3]),
        before=1,
        after=1,
        max_chars=budget,
        collections_path=str(local_workspace.collections_dir),
    )

    assert payload["limits"]["max_chars"] == budget
    assert payload["truncated"]["chars"] is True
    assert [chunk["chunk"] for chunk in payload["chunks"]] == [3, 4]
    assert payload["chunks"][0]["role"] == "match"
    assert payload["chunks"][0]["text"] == CHUNKS[3]
    assert payload["window"]["chunks_omitted"] == 1


def test_a_request_cannot_ask_for_the_whole_document(
    local_workspace: Any, seed_v2_collection: Any
) -> None:
    many = [_chunk(i) for i in range(40)]
    seed_v2_collection(
        local_workspace.collections_dir, "docs-demo", documents=[_document(many)]
    )

    payload = expand(
        _reference(20, many[20]),
        before=1000,
        after=1000,
        collections_path=str(local_workspace.collections_dir),
    )

    assert payload["window"]["requested_before"] == 5
    assert payload["window"]["requested_after"] == 5
    assert payload["window"]["returned_chunks"] == 9
    assert payload["truncated"]["chunks"] is True


# --- R4: stale references -----------------------------------------------------


def test_expand_refuses_a_stale_reference(
    local_workspace: Any, seed_v2_collection: Any
) -> None:
    seed_v2_collection(
        local_workspace.collections_dir, "docs-demo", documents=[_document(CHUNKS)]
    )
    reference = _reference(3, CHUNKS[3])
    assert (
        expand(reference, collections_path=str(local_workspace.collections_dir))[
            "chunks"
        ][1]["text"]
        == CHUNKS[3]
    )

    # Re-index the fixture so the anchored chunk at the same offset is other text.
    changed = list(CHUNKS)
    changed[3] = "Section 3\nA different paragraph now sits at this offset."
    seed_v2_collection(
        local_workspace.collections_dir, "docs-demo", documents=[_document(changed)]
    )

    with pytest.raises(StaleReferenceError) as caught:
        expand(reference, collections_path=str(local_workspace.collections_dir))

    error = caught.value
    assert error.reason == "chunk-changed"
    assert error.collection == "docs-demo"
    assert error.reference == reference
    assert error.document_id == "notes.md"
    assert error.chunk == 3
    # The message is what a caller actually sees: name the collection and the ref.
    assert "docs-demo" in str(error)
    assert reference in str(error)


def test_expand_refuses_a_reference_whose_chunk_is_gone(
    local_workspace: Any, seed_v2_collection: Any
) -> None:
    seed_v2_collection(
        local_workspace.collections_dir, "docs-demo", documents=[_document(CHUNKS)]
    )
    reference = _reference(5, CHUNKS[5])

    # Re-index smaller: offset 5 no longer exists, and returning whatever chunk
    # is last would be the silently-wrong answer this contract forbids.
    seed_v2_collection(
        local_workspace.collections_dir,
        "docs-demo",
        documents=[_document(CHUNKS[:2])],
    )

    with pytest.raises(StaleReferenceError) as caught:
        expand(reference, collections_path=str(local_workspace.collections_dir))
    assert caught.value.reason == "chunk-missing"


# --- R5: deleted collection ---------------------------------------------------


def test_expand_of_a_deleted_collection_names_the_collection(
    local_workspace: Any, seed_v2_collection: Any, cli_context: Any
) -> None:
    seed_v2_collection(
        local_workspace.collections_dir, "docs-demo", documents=[_document(CHUNKS)]
    )
    reference = _reference(3, CHUNKS[3])
    shutil.rmtree(local_workspace.collections_dir / "docs-demo")

    with pytest.raises(StaleReferenceError) as caught:
        expand(reference, collections_path=str(local_workspace.collections_dir))
    assert caught.value.reason == "collection-missing"
    assert caught.value.collection == "docs-demo"
    assert "docs-demo" in str(caught.value)

    patcher = cli_context(local_workspace.collections_dir)
    try:
        result = runner.invoke(expand_cmd.app, [reference, "--json"])
    finally:
        patcher.stop()

    body = json.loads(result.stdout)
    assert result.exit_code == 1
    assert body["type"] == "StaleReferenceError"
    assert "docs-demo" in body["error"]
    assert reference in body["error"]


@pytest.mark.parametrize("definition", [False, True])
def test_human_search_command_expands_in_the_effective_store(
    local_workspace, seed_v2_collection, stub_v2_embedding, definition
):
    import shlex
    from indexed.cli.app import app
    from indexed.config import get_collections_path, get_global_root
    from indexed.protocols.reference import decode_reference

    global_dir = get_collections_path(get_global_root())
    for directory, store in (
        (local_workspace.collections_dir, "local"),
        (global_dir, "global"),
    ):
        raw = f"# /corpus/notes.md\nPassage from {store} store"
        seed_v2_collection(
            directory, "docs-demo", documents=[_document(["notes.md", raw])]
        )
    if definition:
        (local_workspace.root / "indexed.toml").write_text(
            'version = 1\n[collections]\nuse = ["docs-demo"]\n'
        )
    result = runner.invoke(
        app, ["--local", "index", "search", "Passage", "--min-relevance", "0"]
    )
    assert result.exit_code == 0, result.output
    assert "Next  indexed" in result.stdout
    command = shlex.split(
        next(
            line for line in result.stdout.splitlines() if line.startswith("Next  ")
        ).removeprefix("Next  ")
    )
    expected = "global" if definition else "local"
    assert ("--local" in command) == (not definition)
    raw = f"# /corpus/notes.md\nPassage from {expected} store"
    assert decode_reference(command[-1]) == ResultReference(
        "docs-demo", "notes.md", 1, chunk_digest(raw)
    )
    expanded = runner.invoke(app, [*command[1:], "--json"])
    assert expanded.exit_code == 0, expanded.output
    assert json.loads(expanded.stdout)["anchor"]["digest"] == chunk_digest(raw)


@pytest.mark.parametrize("view", ["--compact", "--no-content"])
def test_document_search_lists_one_row_per_hit(
    local_workspace, seed_v2_collection, stub_v2_embedding, monkeypatch, view
):
    from indexed.cli.app import app

    monkeypatch.setenv("INDEXED__CORE__V2__RANKING__MODE", "dense")

    seed_v2_collection(
        local_workspace.collections_dir,
        "docs-demo",
        documents=[
            _document(["A long matching passage."], doc_id=name)
            for name in ("notes.md", "other.md")
        ],
    )
    args = [
        "--local",
        "index",
        "search",
        "matching",
        "--collection",
        "docs-demo",
        "--min-relevance",
        "0",
        view,
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert "docs-demo - 2 documents" in " ".join(result.stdout.split())
    rows = [row for row in result.stdout.splitlines() if "1.00 ########" in row]
    assert len(rows) == 2
    for name in ("notes.md", "other.md"):
        assert f"docs-demo - /corpus/{name}" in result.stdout

    verbose = runner.invoke(app, [*args, "--verbose"])
    assert verbose.exit_code == 0, verbose.output
    assert (
        "/corpus/notes.md" in verbose.stdout and "Document notes.md" in verbose.stdout
    )
    assert "Score 1.0000 (cosine)" in verbose.stdout
    assert "A long matching passage" not in verbose.stdout
    assert "index expand" not in verbose.stdout
