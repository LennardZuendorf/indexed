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
        assert "notes / Cross-engine relevance" in text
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
        assert "notes / Cross-engine relevance" in text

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
        assert "src / search.md" in text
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
        section = text[text.index("⌜\n") :]
        assert "InvalidationEntries" not in section
        assert "are dropped" in section
        assert "\x1b" not in section
        assert "\x07" not in section


class TestCompactMatchPreview:
    def _other_lines(self, console: Console) -> List[str]:
        output = console.export_text()
        lines = output.splitlines()
        start = next(i for i, line in enumerate(lines) if line.strip() == "⌟")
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
        preview_line = next(
            line for line in lines[match_index + 1 :] if "Entries" in line
        )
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
        preview = next(
            line for line in lines[match_index + 1 :] if "word " in line
        ).strip()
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


def _identity_results() -> Dict[str, Any]:
    """Two documents; the first matched by name only *and* by one real passage.

    The numbers are the measured dogfood payload for
    ``indexed search "abstention floor"`` (#427's case): the identity chunk
    scores 0.3676 (rel 0.8162) while the document's best passage scores 0.8777
    (rel 0.5611), so the name match out-scores the content. The second
    document has one real passage at 0.7750 (rel 0.6125).
    """
    return {
        "code": {
            "scoreKind": "l2_squared",
            "results": [
                {
                    "id": "docs/spec/eval/abstention-floor-2026-12-02.md",
                    "path": "/repo/docs/spec/eval/abstention-floor-2026-12-02.md",
                    "text": "The abstention floor on a real corpus",
                    "matchedChunks": [
                        {
                            "chunkNumber": 8,
                            "score": 0.8777,
                            "content": {
                                "indexedData": (
                                    "min **0.4714**, median **0.554**, max "
                                    "**0.5931**. Ten of ten sit below `0.60`."
                                )
                            },
                        },
                        {
                            "chunkNumber": 0,
                            "score": 0.3676,
                            "content": {
                                "indexedData": (
                                    "docs/spec/eval/abstention-floor-2026-12-02.md"
                                )
                            },
                        },
                    ],
                },
                {
                    "id": "tests/test_v2_abstention_floor.py",
                    "path": "/repo/tests/test_v2_abstention_floor.py",
                    "matchedChunks": [
                        {
                            "chunkNumber": 7,
                            "score": 0.7750,
                            "content": {"indexedData": "assert payload['abstained']"},
                        }
                    ],
                },
            ],
        }
    }


class TestADocumentRowIsNeverItsFilenameChunk:
    """#427 ordered the identity chunk last in the payload; the one-row views
    must not resurrect it as the document's headline number (#449 rewrite)."""

    def test_document_row_is_the_best_passage_not_the_name_match(self) -> None:
        ranked = search_render._ranked_hits(_identity_results(), documents=True)

        by_doc = {hit["doc_id"]: hit for hit in ranked}
        row = by_doc["docs/spec/eval/abstention-floor-2026-12-02.md"]
        assert row["chunk"]["chunkNumber"] == 8
        assert row.get("score") == 0.8777

    def test_a_more_relevant_passage_ranks_its_document_first(self) -> None:
        """Rank must follow the number in the row's own column. The engine
        admitted the abstention document first because its identity chunk was
        the best-scoring *chunk* — so its order still ranked a filename match
        above a real passage (#427 fixed this inside a document's hits; this is
        the same defect between documents)."""
        ranked = search_render._ranked_hits(_identity_results(), documents=True)

        assert [hit["doc_id"] for hit in ranked] == [
            "tests/test_v2_abstention_floor.py",
            "docs/spec/eval/abstention-floor-2026-12-02.md",
        ]
        assert [hit.get("score") for hit in ranked] == [0.7750, 0.8777]

    def test_the_per_chunk_view_still_lists_every_content_chunk(self) -> None:
        ranked = search_render._ranked_hits(_identity_results(), documents=False)

        # Two content hits; the identity chunk is not highlighted (card view
        # renders it as "Matched by document name" only when it is all there is).
        assert [hit["chunk"]["chunkNumber"] for hit in ranked] == [7, 8]

    def test_a_name_only_document_keeps_its_identity_chunk(self) -> None:
        results = {
            "code": {
                "scoreKind": "l2_squared",
                "results": [
                    {
                        "id": "docs/CHANGELOG.md",
                        "path": "/repo/docs/CHANGELOG.md",
                        "matchedChunks": [
                            {
                                "chunkNumber": 0,
                                "score": 0.31,
                                "content": {"indexedData": "docs/CHANGELOG.md"},
                            }
                        ],
                    }
                ],
            }
        }

        ranked = search_render._ranked_hits(results, documents=True)

        assert len(ranked) == 1
        assert ranked[0]["chunk"]["chunkNumber"] == 0

    def test_compact_list_prints_the_passage_relevance(self, record_console) -> None:
        search_render.format_search_results_compact(
            "query", results=_identity_results(), limit=10
        )

        text = record_console.export_text()
        # The document's best passage (0.8777 -> rel 0.5612), not the name
        # match's 0.3676 -> rel 0.8162.
        assert "rel 0.5612" in text
        assert "rel 0.8162" not in text
        # And the list is ranked by that column: the stronger passage lists first.
        assert text.index("test_v2_abstention_floor.py") < text.index(
            "abstention-floor-2026-12-02.md"
        )

    def test_rows_sort_within_a_collection_and_collections_stay_grouped(
        self,
    ) -> None:
        """:func:`_ranked_hits` sorts per collection on purpose: the compact view
        caps ``--limit`` with a downstream ``groupby`` on the collection, which a
        global re-sort would shred into one-row groups."""
        results = {
            "code": {
                "scoreKind": "l2_squared",
                "results": [
                    {
                        "id": "code/lo.py",
                        "matchedChunks": [
                            {
                                "chunkNumber": 3,
                                "score": 0.9,
                                "content": {"indexedData": "lo"},
                            }
                        ],
                    },
                    {
                        "id": "code/hi.py",
                        "matchedChunks": [
                            {
                                "chunkNumber": 4,
                                "score": 0.2,
                                "content": {"indexedData": "hi"},
                            }
                        ],
                    },
                ],
            },
            "wiki": {
                "scoreKind": "l2_squared",
                "results": [
                    {
                        "id": "wiki/only.md",
                        "matchedChunks": [
                            {
                                "chunkNumber": 1,
                                "score": 0.5,
                                "content": {"indexedData": "only"},
                            }
                        ],
                    }
                ],
            },
        }

        ranked = search_render._ranked_hits(results, documents=True)

        assert [(hit["collection"], hit["doc_id"]) for hit in ranked] == [
            ("code", "code/hi.py"),
            ("code", "code/lo.py"),
            ("wiki", "wiki/only.md"),
        ]


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("width", [48, 80])
def test_document_lists_fold_long_filenames_and_keep_collection(
    compact, width, monkeypatch
):
    from rich.cells import cell_len

    target = Console(width=width, record=True)
    monkeypatch.setattr(search_render, "console", target)
    filename = "界" * 32 + "-distinguishing-tail.md"
    data = {}
    for collection in ("manual", "archive"):
        data.update(
            _results(
                collection=collection,
                url=f"file:///corpus/{collection}/{filename}",
                text="This passage should stay hidden.",
                score=0.75,
            )
        )
    if compact:
        search_render.format_search_results_compact("q", data)
    else:
        search_render.format_search_results("q", data, show_content=False)

    output = target.export_text()
    lines = output.splitlines()
    first = next(i for i, line in enumerate(lines) if line.lstrip().startswith("1 "))
    second = next(i for i, line in enumerate(lines) if line.lstrip().startswith("2 "))
    for collection, rows in zip(
        ("manual", "archive"), (lines[first:second], lines[second:])
    ):
        title_row = rows[0]
        assert title_row[6:].startswith(f"{collection} /")
        title_text = "".join(
            row[6:].split("  ")[0].rstrip()
            for row in rows
            if row == title_row or "rel " not in row
        )
        assert filename in title_text
        relevance_row = next(row for row in rows if "rel 0.7500" in row)
        if width == 48:
            assert relevance_row != title_row and relevance_row.startswith(" " * 6)
        else:
            assert relevance_row == title_row
            assert cell_len(relevance_row) == width
        assert all(cell_len(row) <= width for row in rows)
    assert "This passage should stay hidden." not in output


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
    section = output[output.index("⌟\n") + 2 :]
    # The same document must not be named by two different chunk headings.
    assert "Overview" in section
    assert "notes / Details" not in section
    assert section.count("notes / Overview") == 2
    assert "Details" in section


@pytest.mark.parametrize("width", [48, 80, 120])
def test_shared_columns_and_locators(width, monkeypatch):
    from rich.cells import cell_len

    target = Console(record=True, width=width, force_terminal=False)
    monkeypatch.setattr(search_render, "console", target)
    data = {}
    for i in range(11):
        name = f"col{i}"
        raw = _results(
            collection=name,
            headings=("界" * 60 if i == 0 else f"title{i}",),
            score=1.2 - i / 10,
            text=f"passage {i}",
            url=None,
        )
        meta = raw[name]["results"][0]["matchedChunks"][0]["content"]["metadata"]
        meta["commentUrl"] = f"https://example.org/comments/{i}"
        raw[name]["scoreKind"] = "hybrid" if i % 2 else "cosine"
        data.update(raw)

    search_render.format_search_results("query", data, limit=10)
    output = target.export_text()
    assert "10 of 11 hits across 11 collections" in output
    lines = output.splitlines()
    starts = []
    meters = []
    score_starts = []
    for i in range(10):
        row = next(line for line in lines if f"col{i} /" in line)
        start = cell_len(row[: row.index(f"col{i} /")])
        assert row[:start].strip() == str(i + 1)
        starts.append(start)
        for value in (f"https://example.org/comments/{i}", f"passage {i}"):
            line = next(line for line in lines if value in line)
            assert line.index(value) == start
        score_row = next(line for line in lines if f"rel {1.2 - i / 10:.4f}" in line)
        score_starts.append(cell_len(score_row[: score_row.index("rel ")]))
        meter = score_row.split()[-1]
        assert len(meter) == 8 and set(meter) <= set("⣿⣀")
        meters.append(cell_len(score_row[: score_row.index(meter)]))
        if width == 48:
            assert score_row != row and score_row.index("rel ") == start
        else:
            assert score_row == row
    assert len(set(starts)) == len(set(meters)) == len(set(score_starts)) == 1
    assert "rel 1.2000" in output and "⣿" * 8 in output


@pytest.mark.parametrize("missing", ["id", "chunkNumber", "content"])
def test_missing_identity_omits_expand_command(record_console, missing):
    data = _results()
    doc = data["notes"]["results"][0]
    del (doc if missing == "id" else doc["matchedChunks"][0])[missing]
    search_render.format_search_results("query", data)
    assert "Expand hit" not in record_console.export_text()


def test_ascii_console_uses_encodable_graphics_and_locators(monkeypatch):
    import io

    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    target = Console(file=stream, width=80, force_terminal=False)
    monkeypatch.setattr(search_render, "console", target)
    data = _results(text="example")
    search_render.format_search_results("query", data)
    stream.seek(0)
    output = stream.read()
    assert "Rerank > Cross-engine relevance" in output
    assert "#######-" in output


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ({"file_path": "/repo/client.py", "start_line": 47, "end_line": 70}, "L48–71"),
        ({"page": 8}, "page 8"),
    ],
)
def test_location_uses_the_stored_chunk_metadata(record_console, meta, expected):
    data = _results(url="file:///repo/client.py", headings=None)
    data["notes"]["results"][0]["matchedChunks"][0]["content"]["metadata"] = meta
    search_render.format_search_results("query", data)
    output = record_console.export_text()
    assert expected in output
    assert "notes / client.py" in output


def test_boolean_chunk_number_cannot_produce_a_reference(record_console):
    data = _results()
    data["notes"]["results"][0]["matchedChunks"][0]["chunkNumber"] = True
    search_render.format_search_results("query", data)
    assert "indexed index expand" not in record_console.export_text()


def test_local_path_is_short_in_workspace_and_full_in_verbose(
    record_console, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "docs" / "retry.md"
    data = _results(url=path.as_uri(), path=str(path), headings=None)
    search_render.format_search_results("query", data)
    text = record_console.export_text()
    assert "docs/retry.md" in text
    assert str(tmp_path) not in text

    search_render.format_search_results("query", data, verbose=True)
    assert str(path) in record_console.export_text()


def test_file_outside_workspace_keeps_absolute_locator(
    record_console, tmp_path, monkeypatch
):
    workspace = tmp_path / "docs"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    path = tmp_path / "docs-other" / "retry.md"
    data = _results(url=path.as_uri(), path=str(path))
    search_render.format_search_results("query", data)
    assert str(path) in record_console.export_text()


@pytest.mark.parametrize("prefix", ["Retry policy > Backoff", "Backoff"])
def test_excerpt_omits_only_its_repeated_heading(record_console, prefix):
    raw = f"{prefix}\nWait a moment.\nBackoff"
    data = _results(
        url="file:///repo/retry.md", headings=("Retry policy", "Backoff"), text=raw
    )
    search_render.format_search_results("query", data)
    output = record_console.export_text()
    assert "Retry policy › Backoff" in output
    assert "Wait a moment." in output
    assert output.count("Backoff") == 2

    from indexed.protocols.reference import chunk_digest, decode_reference

    token = output.split("indexed index expand ")[1].strip()
    assert decode_reference(token).digest == chunk_digest(raw)


@pytest.mark.parametrize("width", [48, 80, 120])
@pytest.mark.parametrize(
    ("kind", "raw", "relevance", "filled"),
    [
        (None, 0.75, "0.6250", 5),
        ("cosine", 0.75, "0.7500", 6),
        ("rerank", -1.0, "0.2689", 2),
    ],
)
def test_compact_meter_shares_its_displayed_relevance(
    width, kind, raw, relevance, filled, monkeypatch
):
    target = Console(width=width, record=True)
    monkeypatch.setattr(search_render, "console", target)
    data = _results(collection="docs", url="file:///corpus/retry.md", score=raw)
    if kind is None:
        del data["docs"]["scoreKind"]
    else:
        data["docs"]["scoreKind"] = kind
    search_render.format_search_results_compact("q", data)
    heading, title_row, *continuation = target.export_text().strip().splitlines()
    assert "1 document" in heading and "retry.md" in title_row
    assert len(continuation) == (1 if width == 48 else 0)
    score_row = title_row if width > 48 else continuation[0]
    assert score_row.endswith(f"rel {relevance}  " + "⣿" * filled + "⣀" * (8 - filled))

    search_render.format_search_results_compact("q", data, verbose=True)
    assert f"Score {raw:.4f} ({kind or 'l2_squared'})" in target.export_text()


def test_compact_narrow_score_keeps_the_meter_beside_relevance(monkeypatch):
    target = Console(width=36, record=True)
    monkeypatch.setattr(search_render, "console", target)
    data = _results(collection="docs", url="file:///corpus/retry.md", score=2.5)
    data["docs"]["scoreKind"] = "rerank"

    search_render.format_search_results_compact("q", data)

    output = target.export_text()
    assert "      rel 0.9241  ⣿⣿⣿⣿⣿⣿⣿⣀" in output
    # The raw logit is a --verbose view — never a second number on the default row.
    assert "2.5000" not in output

    search_render.format_search_results_compact("q", data, verbose=True)

    assert "Score 2.5000 (rerank)" in target.export_text()


def test_truecolor_meter_has_dim_label_and_track_but_full_cobalt_fill(monkeypatch):
    from io import StringIO
    from rich.color import Color
    from rich.text import Text

    standard_stream = StringIO()
    standard = Console(
        file=standard_stream,
        width=80,
        force_terminal=True,
        color_system="standard",
        no_color=False,
    )
    monkeypatch.setattr(search_render, "console", standard)
    search_render.format_search_results("query", _results(score=0.5))
    parsed_standard = Text.from_ansi(standard_stream.getvalue())
    standard_fill = parsed_standard.get_style_at_offset(
        standard, parsed_standard.plain.index("⣿")
    )
    assert standard_fill.color == Color.parse("color(12)")

    forwarded_stream = StringIO()
    eight_bit = Console(
        file=forwarded_stream,
        force_terminal=True,
        color_system="256",
        no_color=False,
    )
    plain = Console(file=StringIO(), color_system=None)
    eight_bit.print(search_render.locator_heading("Collection", target=plain))

    stream = StringIO()
    tty = Console(
        file=stream,
        width=80,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
    )
    monkeypatch.setattr(search_render, "console", tty)
    search_render.format_search_results("query", _results(score=0.5))
    parsed = Text.from_ansi(stream.getvalue())
    score = parsed.get_style_at_offset(tty, parsed.plain.index("rel 0.5000"))
    fill = parsed.get_style_at_offset(tty, parsed.plain.index("⣿"))
    track = parsed.get_style_at_offset(tty, parsed.plain.index("⣀"))
    assert score.dim and track.dim
    assert fill.color == Color.parse("#2340ff")
    assert not fill.dim and not fill.bold
    assert "\x1b[38;" not in forwarded_stream.getvalue()


def _two_docs(collection: str, *, score_a: float, score_b: float) -> Dict[str, Any]:
    def doc(letter: str, score: float) -> Dict[str, Any]:
        return {
            "id": f"{collection}/{letter}.md",
            "path": f"/corpus/{collection}/{letter}.md",
            "matchedChunks": [
                {
                    "chunkNumber": 1,
                    "score": score,
                    "content": {"indexedData": f"passage {letter} from {collection}"},
                }
            ],
        }

    return {
        collection: {
            "scoreKind": "cosine",
            "results": [doc("a", score_a), doc("b", score_b)],
        }
    }


def test_limit_caps_the_total_in_the_passage_view_and_per_collection_in_the_list(
    monkeypatch,
) -> None:
    """`--limit` means two things, and `--help` says so (measured on dogfood).

    The passage view spends the cap on the page (``hits[:limit]``), so a
    three-collection scope with ``--limit 2`` prints two rows and says ``2 of N``;
    the list-only views spend it per collection, so the same call lists two
    documents from each source and ``--json`` carries that same per-collection
    cap. The option help and docs/reference/search-output.md state both rules.
    """
    data: Dict[str, Any] = {}
    for index, collection in enumerate(("wiki", "issues", "code")):
        data.update(_two_docs(collection, score_a=0.9 - index / 10, score_b=0.7))

    def fresh() -> Console:
        target = Console(record=True, width=200, no_color=True, force_terminal=False)
        monkeypatch.setattr(search_render, "console", target)
        return target

    target = fresh()
    search_render.format_search_results("query", data, limit=2)
    passage = target.export_text()
    assert "2 of 6 hits across 3 collections" in passage
    assert "wiki / a.md" in passage
    assert "code / a.md" not in passage

    target = fresh()
    search_render.format_search_results_compact("query", data, limit=2)
    listing = target.export_text()
    assert "6 documents across 3 collections" in listing
    for collection in ("wiki", "issues", "code"):
        assert f"{collection} / a.md" in listing
        assert f"{collection} / b.md" in listing


def _docs(collection: str, count: int) -> Dict[str, Any]:
    """One collection whose payload holds exactly ``count`` documents."""

    def doc(letter: str) -> Dict[str, Any]:
        return {
            "id": f"{collection}/{letter}.md",
            "path": f"/corpus/{collection}/{letter}.md",
            "matchedChunks": [
                {
                    "chunkNumber": 1,
                    "score": 0.8,
                    "content": {"indexedData": f"passage {letter} from {collection}"},
                }
            ],
        }

    return {
        collection: {
            "scoreKind": "cosine",
            "results": [doc(letter) for letter in "abcdef"[:count]],
        }
    }


def _three_collections(docs_each: int) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    for collection in ("wiki", "issues", "code"):
        data.update(_docs(collection, docs_each))
    return data


def test_a_filled_quota_is_announced_in_both_shapes(monkeypatch) -> None:
    """A capped fetch must not read as the whole answer (#470, measured on dogfood).

    ``--limit`` caps the fetch at N documents per collection, so the size of what
    came back is not the number that matched. On the dogfood scope the same query
    printed ``9`` / ``22`` / ``62`` / ``68 documents`` at ``--limit 3/10/50/500``:
    the heading stated a cap-dependent count as the total, and
    ``docs/spec/concepts/output-formats.md`` already requires a capped page never
    read as the whole answer. Both shapes now name the cap when a collection
    filled its quota; the counts and the cap are unchanged.
    """
    data = _three_collections(docs_each=2)

    def fresh() -> Console:
        target = Console(record=True, width=200, no_color=True, force_terminal=False)
        monkeypatch.setattr(search_render, "console", target)
        return target

    for render, expected in (
        (search_render.format_search_results, "2 of 6 hits across 3 collections"),
        (
            search_render.format_search_results_compact,
            "6 documents across 3 collections",
        ),
    ):
        target = fresh()
        render("query", data, limit=2)
        heading = target.export_text().splitlines()[0]
        assert expected in heading
        assert "top 2 per collection, more may match" in heading, heading


def test_an_unfilled_quota_stays_quiet(monkeypatch) -> None:
    """No collection reached the cap, so there is nothing to announce."""
    data = _three_collections(docs_each=1)

    def fresh() -> Console:
        target = Console(record=True, width=200, no_color=True, force_terminal=False)
        monkeypatch.setattr(search_render, "console", target)
        return target

    target = fresh()
    search_render.format_search_results_compact("query", data, limit=2)
    listing = target.export_text()
    assert "3 documents across 3 collections" in listing
    assert "more may match" not in listing

    target = fresh()
    search_render.format_search_results("query", data, limit=2)
    assert "more may match" not in target.export_text()


def _after_the_floor() -> Dict[str, Any]:
    """A capped fetch, as the renderer sees it once the floor dropped one document.

    ``wiki`` and ``issues`` came back at the cap of 2; ``code`` returned 2 and
    lost one to ``apply_relevance_floor``, so the payload holds 5 documents where
    the fetch held 6.
    """
    data = _docs("wiki", 2)
    data.update(_docs("issues", 2))
    data.update(_docs("code", 1))
    return data


def _recorder(monkeypatch) -> Console:
    target = Console(record=True, width=200, no_color=True, force_terminal=False)
    monkeypatch.setattr(search_render, "console", target)
    return target


def test_the_cap_note_survives_the_relevance_floor(monkeypatch) -> None:
    """The notice names the fetch, not what the floor left behind (#470).

    ``apply_relevance_floor`` deletes whole documents below ``min_relevance``
    from the payload handed to the renderer, so a capped fetch can arrive one
    document short in every collection and lose its note — and the heading then
    reads as a total again. The cap is a fact of the fetch, passed in as such.
    """
    data = _after_the_floor()

    for render, expected in (
        (search_render.format_search_results, "2 of 5 hits across 3 collections"),
        (
            search_render.format_search_results_compact,
            "5 documents across 3 collections",
        ),
    ):
        target = _recorder(monkeypatch)
        render("query", data, limit=2, capped=True)
        heading = target.export_text().splitlines()[0]
        assert expected in heading
        assert "top 2 per collection, more may match" in heading, heading


def test_the_cap_note_follows_the_fetch_not_the_floor(monkeypatch) -> None:
    """The flag wins over what the payload happens to look like.

    ``capped=False`` silences the note even on a payload a collection fills, and
    the ``None`` default still derives it from the payload for direct callers.
    """
    data = _after_the_floor()

    target = _recorder(monkeypatch)
    search_render.format_search_results_compact("query", data, limit=2, capped=False)
    listing = target.export_text()
    assert "5 documents across 3 collections" in listing
    assert "more may match" not in listing

    target = _recorder(monkeypatch)
    search_render.format_search_results("query", data, limit=2, capped=False)
    assert "more may match" not in target.export_text()

    filled = _three_collections(docs_each=2)
    for render, expected in (
        (search_render.format_search_results, "2 of 6 hits across 3 collections"),
        (
            search_render.format_search_results_compact,
            "6 documents across 3 collections",
        ),
    ):
        target = _recorder(monkeypatch)
        render("query", filled, limit=2)
        heading = target.export_text().splitlines()[0]
        assert expected in heading
        assert "top 2 per collection, more may match" in heading, heading
