"""Tests for ``embedding_text`` — the embedder sees content, not location.

Regression net for the path-dependent relevance measured in #397: the v1
parsers prefix every chunk with its absolute source path, and that prefix used
to reach the embedder, so a short document's vector described where the file
lives rather than what it says.
"""

from __future__ import annotations

import pytest

from indexed.utils.provenance import embedding_text

pytestmark = pytest.mark.unit

PATH = "/tmp/pytest-of-agent/pytest-0/test_something0/corpus/needle-late.txt"
BODY = "the late report is due on friday"


def test_strips_plaintext_absolute_path_prefix() -> None:
    text = f"{PATH}\n{BODY}"
    assert embedding_text(text, {"file_path": PATH}) == BODY


def test_strips_code_commented_path_prefix() -> None:
    text = f"# {PATH}\n{BODY}"
    assert embedding_text(text, {"file_path": PATH}) == BODY


def test_leaves_text_that_does_not_start_with_the_path() -> None:
    text = f"Heading\n{BODY}"
    assert embedding_text(text, {"file_path": PATH}) == text


def test_leaves_a_different_path_prefix_alone() -> None:
    """Only the chunk's own path is context; anything else is content."""
    other = "/tmp/other/file.txt"
    text = f"{other}\n{BODY}"
    assert embedding_text(text, {"file_path": PATH}) == text


def test_chunk_without_metadata_is_returned_unchanged() -> None:
    # The v1 relative-path chunk carries no metadata: it IS the file's name, and
    # is the only vector a filename query can match.
    assert embedding_text("corpus/needle-late.txt", {}) == "corpus/needle-late.txt"


def test_metadata_without_file_path_is_returned_unchanged() -> None:
    text = f"# Heading\n{BODY}"
    assert embedding_text(text, {"language": "python"}) == text


def test_empty_text_is_returned_unchanged() -> None:
    assert embedding_text("", {"file_path": PATH}) == ""
