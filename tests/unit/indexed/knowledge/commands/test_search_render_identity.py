"""Result identity in the human search view (issue #109 slice 1).

A search hit used to be identified by a raw document UUID / opaque id in the
detail card and in every "Other Search Query Matches" line. These tests pin the
replacement: a human label, a real location (URL or path), the raw id only on
request, and an excerpt preview on the compact lines — all of it untrusted
content, so markup and terminal control characters must never reach the
terminal raw.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import pytest
from rich.console import Console

from indexed.cli.knowledge.commands import search_render

pytestmark = pytest.mark.unit

_DOC_UUID = "8f14e45f-ceea-467f-a91b-2f0d5f3f9b1c"


def _results(
    *,
    collection: str = "notes",
    doc_id: str = _DOC_UUID,
    url: Optional[str] = "https://outline.example/page-42",
    path: Optional[str] = None,
    text: Optional[
        str
    ] = "## Output shape\n\nAgents get one payload, documents grouped.",
    headings: Optional[Sequence[str]] = ("Rerank", "Cross-engine relevance"),
    score: float = 0.91,
    source_url: Optional[str] = None,
    extra_docs: Sequence[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    content: Dict[str, Any] = {"indexedData": text}
    if headings is not None:
        content["metadata"] = {"headings": list(headings)}
    doc: Dict[str, Any] = {
        "id": doc_id,
        "matchedChunks": [{"chunkNumber": 1, "score": score, "content": content}],
    }
    if url is not None:
        doc["url"] = url
    if path is not None:
        doc["path"] = path
    collection_result: Dict[str, Any] = {
        "scoreKind": "cosine",
        "results": [doc, *extra_docs],
    }
    if source_url is not None:
        collection_result["sourceUrl"] = source_url
    return {collection: collection_result}


@pytest.fixture()
def record_console(monkeypatch) -> Console:
    console = Console(record=True, width=200, no_color=True, force_terminal=False)
    monkeypatch.setattr(search_render, "console", console)
    return console


class TestTopResultCard:
    def test_names_the_document_instead_of_its_raw_id(self, record_console) -> None:
        search_render.format_search_results("query", results=_results(), limit=5)

        text = record_console.export_text()
        assert "Title" in text
        assert "Cross-engine relevance" in text
        assert _DOC_UUID not in text
        assert "Document" not in text

    def test_raw_id_is_shown_only_when_verbose(self, record_console) -> None:
        search_render.format_search_results(
            "query", results=_results(), limit=5, verbose=True
        )

        text = record_console.export_text()
        assert "Document" in text
        assert _DOC_UUID in text
        # The human label stays the primary identity row.
        assert "Title" in text

    def test_files_result_shows_a_path_row_not_a_file_url(self, record_console) -> None:
        search_render.format_search_results(
            "query",
            results=_results(
                collection="src",
                doc_id="docs/search.md",
                url="file:///repo/docs/search.md",
                path="/repo/docs/search.md",
                headings=None,
                text=None,
            ),
            limit=5,
        )

        text = record_console.export_text()
        assert "Path" in text
        assert "/repo/docs/search.md" in text
        assert "file://" not in text
        # No heading and no document text -> the file's basename is the label.
        assert "search.md" in text

    def test_relative_url_is_resolved_against_the_collection_source_url(
        self, record_console
    ) -> None:
        search_render.format_search_results(
            "query",
            results=_results(
                doc_id="ABC-1",
                url="browse/ABC-1",
                headings=None,
                text=None,
                source_url="https://example.atlassian.net",
            ),
            limit=5,
        )

        text = record_console.export_text()
        assert "https://example.atlassian.net/browse/ABC-1" in text
        assert "(relative)" not in text

    def test_relative_url_without_a_base_is_shown_as_relative(
        self, record_console
    ) -> None:
        search_render.format_search_results(
            "query",
            results=_results(doc_id="ABC-1", url="browse/ABC-1", headings=None),
            limit=5,
        )

        text = record_console.export_text()
        assert "browse/ABC-1 (relative)" in text

    def test_markup_in_a_title_is_not_interpreted(self, record_console) -> None:
        search_render.format_search_results(
            "query",
            results=_results(headings=("[bold red]pwned[/]",)),
            limit=5,
        )

        text = record_console.export_text()
        assert "[bold red]pwned[/]" in text

    def test_control_characters_in_a_title_are_stripped(self, record_console) -> None:
        search_render.format_search_results(
            "query",
            results=_results(headings=("Re\x1b[31mlease\x07 notes",)),
            limit=5,
        )

        text = record_console.export_text()
        assert "Release notes" in text
        assert "\x1b" not in text
        assert "\x07" not in text

    def test_v1_store_path_is_not_shown_instead_of_the_source_file(
        self, record_console
    ) -> None:
        """v1's ``path`` is the on-disk document JSON, not the source file."""
        search_render.format_search_results(
            "query",
            results=_results(
                collection="docs-demo",
                doc_id="caching.md",
                url="file:///repo/docs/caching.md",
                path="docs-demo/documents/caching.md.json",
                headings=("Caching notes", "Invalidation"),
            ),
            limit=5,
        )

        text = record_console.export_text()
        assert "/repo/docs/caching.md" in text
        assert "documents/caching.md.json" not in text

    def test_label_uses_the_source_basename_not_the_store_document_json(
        self, record_console
    ) -> None:
        search_render.format_search_results(
            "query",
            results=_results(
                collection="docs-demo",
                doc_id="cache.py",
                url="file:///repo/docs/cache.py",
                path="docs-demo/documents/cache.py.json",
                headings=None,
                text=None,
            ),
            limit=5,
        )

        text = record_console.export_text()
        assert "cache.py" in text
        assert "cache.py.json" not in text

    def test_excerpt_keeps_line_breaks_but_strips_escapes(self, record_console) -> None:
        """A control strip must not glue an excerpt's lines together."""
        search_render.format_search_results(
            "query",
            results=_results(
                headings=("Caching notes", "Invalidation"),
                text="Caching notes > Invalidation\nEntries\x1b[31m are dropped\x07.",
            ),
            limit=5,
        )

        text = record_console.export_text()
        section = text[text.index("Top Result Excerpt") :]
        assert "InvalidationEntries" not in section
        assert "are dropped" in section
        assert "\x1b" not in section
        assert "\x07" not in section


class TestCompactMatchPreview:
    def _other_lines(self, console: Console) -> List[str]:
        output = console.export_text()
        lines = output.splitlines()
        start = next(
            i for i, line in enumerate(lines) if "Other Search Query Matches" in line
        )
        return lines[start:]

    def test_line_uses_the_label_and_keeps_collection_chunk_and_score(
        self, record_console
    ) -> None:
        other = {
            "id": "page-77",
            "url": "https://outline.example/page-77",
            "matchedChunks": [
                {
                    "chunkNumber": 2,
                    "score": 0.5,
                    "content": {
                        "indexedData": "Entries are dropped when the content hash changes.",
                        "metadata": {"headings": ["Caching notes", "Invalidation"]},
                    },
                }
            ],
        }
        search_render.format_search_results(
            "query", results=_results(extra_docs=[other]), limit=5
        )

        lines = self._other_lines(record_console)
        match_line = next(line for line in lines if "Invalidation" in line)
        assert "notes" in match_line  # collection
        assert "Chunk 1" in match_line
        assert "0.5000" in match_line
        assert "page-77" not in match_line

    def test_second_indented_line_is_a_one_line_preview(self, record_console) -> None:
        other = {
            "id": "page-77",
            "matchedChunks": [
                {
                    "chunkNumber": 2,
                    "score": 0.5,
                    "content": {
                        "indexedData": "Entries are dropped\n\nwhen the hash changes.",
                        "metadata": {"headings": ["Invalidation"]},
                    },
                }
            ],
        }
        search_render.format_search_results(
            "query", results=_results(extra_docs=[other]), limit=5
        )

        lines = self._other_lines(record_console)
        match_index = next(i for i, line in enumerate(lines) if "Invalidation" in line)
        preview_line = lines[match_index + 1]
        assert preview_line.startswith("     ")
        assert "Entries are dropped when the hash changes." in preview_line

    def test_preview_is_capped_and_ellipsised(self, record_console) -> None:
        other = {
            "id": "page-77",
            "matchedChunks": [
                {
                    "chunkNumber": 2,
                    "score": 0.5,
                    "content": {
                        "indexedData": "word " * 100,
                        "metadata": {"headings": ["Invalidation"]},
                    },
                }
            ],
        }
        search_render.format_search_results(
            "query", results=_results(extra_docs=[other]), limit=5
        )

        lines = self._other_lines(record_console)
        match_index = next(i for i, line in enumerate(lines) if "Invalidation" in line)
        preview = lines[match_index + 1].strip()
        assert len(preview) <= 120
        assert preview.endswith("...")

    def test_preview_without_content_says_something_honest(
        self, record_console
    ) -> None:
        other: Dict[str, Any] = {
            "id": "page-77",
            "matchedChunks": [{"chunkNumber": 2, "score": 0.5}],
        }
        search_render.format_search_results(
            "query", results=_results(extra_docs=[other]), limit=5
        )

        output = record_console.export_text()
        assert "(no matched text)" in output

    def test_preview_markup_is_not_interpreted(self, record_console) -> None:
        other = {
            "id": "page-77",
            "matchedChunks": [
                {
                    "chunkNumber": 2,
                    "score": 0.5,
                    "content": {
                        "indexedData": "see [bold red]here[/] for details",
                        "metadata": {"headings": ["Invalidation"]},
                    },
                }
            ],
        }
        search_render.format_search_results(
            "query", results=_results(extra_docs=[other]), limit=5
        )

        assert "[bold red]here[/]" in record_console.export_text()


class TestListOnlyViews:
    """``--no-content`` and ``--compact`` list documents too: same identity rule."""

    def test_no_content_list_names_the_document_by_its_label(
        self, record_console
    ) -> None:
        search_render.format_search_results(
            "query", results=_results(), show_content=False
        )

        text = record_console.export_text()
        assert "Cross-engine relevance" in text
        assert _DOC_UUID not in text

    def test_compact_list_uses_the_label_and_keeps_the_score(
        self, record_console
    ) -> None:
        results = {
            "notes": {
                "scoreKind": "cosine",
                "results": [
                    {
                        "id": _DOC_UUID,
                        "score": 0.5,
                        "matchedChunks": [
                            {"content": {"metadata": {"headings": ["Invalidation"]}}}
                        ],
                    }
                ],
            }
        }

        search_render.format_search_results_compact("query", results=results)

        text = record_console.export_text()
        assert "Invalidation" in text
        assert "0.5000" in text
        assert _DOC_UUID not in text


def test_one_document_keeps_one_label_across_its_matched_chunks(
    record_console,
) -> None:
    top = {
        "id": "page-top",
        "url": "https://outline.example/page-top",
        "matchedChunks": [
            {
                "chunkNumber": 1,
                "score": 0.99,
                "content": {
                    "indexedData": "top hit",
                    "metadata": {"headings": ["Top hit"]},
                },
            }
        ],
    }
    other = {
        "id": "page-1",
        "url": "https://outline.example/page-1",
        "matchedChunks": [
            {
                "chunkNumber": 1,
                "score": 0.90,
                "content": {
                    "indexedData": "best chunk",
                    "metadata": {"headings": ["Overview"]},
                },
            },
            {
                "chunkNumber": 2,
                "score": 0.80,
                "content": {
                    "indexedData": "second chunk",
                    "metadata": {"headings": ["Details"]},
                },
            },
        ],
    }
    results = {
        "notes": {"scoreKind": "cosine", "results": [top, other]},
    }

    search_render.format_search_results("query", results=results, limit=5)

    output = record_console.export_text()
    section = output[output.index("Other Search Query Matches") :]
    # The same document must not be named by two different chunk headings.
    assert "Overview" in section
    assert "Details" not in section
