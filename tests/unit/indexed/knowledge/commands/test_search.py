"""Tests for the indexed knowledge search command and formatter.

We focus on realistic behaviors:
- no collections configured
- successful search across collections
- search in a missing collection
- formatter behavior for no results and mixed results
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest
from rich.console import Console
from typer.testing import CliRunner

from indexed.cli.knowledge.commands import search as search_cmd
from indexed.cli.knowledge.commands import search_render
from indexed.core.v1.config_models import CoreV1SearchConfig

pytestmark = pytest.mark.unit

runner = CliRunner()


def _mock_runtime_context():
    mock_config = MagicMock()
    mock_config.resolve_storage_mode.return_value = "global"
    mock_config.get_workspace_preference.return_value = None
    mock_config.store.read.return_value = {}
    return type(
        "MockCtx",
        (),
        {
            "collections_path": Path("/tmp/test-collections"),
            "mode": "global",
            "config_service": mock_config,
        },
    )()


@pytest.fixture(autouse=True)
def _patch_runtime_context():
    with (
        patch(
            "indexed.cli.composition.resolve_collections_context",
            side_effect=lambda *args, **kwargs: _mock_runtime_context(),
        ),
        patch(
            "indexed.cli.utils.storage_info.display_storage_mode_for_command",
            lambda *args, **kwargs: None,
        ),
    ):
        yield


class TestSearchCommand:
    """End-to-end-ish tests for the Typer search command."""

    def test_no_collections_prints_message_and_exits_cleanly(self, monkeypatch):
        """When there are no collections, it should print a hint and not error."""
        # status() returns empty list
        monkeypatch.setattr(search_cmd, "status", lambda *args, **kwargs: [])

        # For this Typer app, the command name is the program; we only pass QUERY
        result = runner.invoke(search_cmd.app, ["test-query"])

        assert result.exit_code == 0
        assert "No collections found to search" in result.stdout
        assert "Next       indexed index create --help" in result.stdout

    def test_missing_specific_collection_exits_with_error(self, monkeypatch):
        """Searching a non-existent collection returns a clear error and exit 1."""
        # status([name]) returns empty list for that collection
        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [])

        # Avoid hitting real logging setup
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)

        result = runner.invoke(
            search_cmd.app, ["test-query", "--collection", "missing"]
        )

        assert result.exit_code == 1
        assert "Collection 'missing' not found" in result.stdout


class TestBlankQuery:
    """A blank query is refused, and never rendered as an answer."""

    def test_json_blank_query_is_an_error_envelope_not_a_result(self, monkeypatch):
        """v1 used to answer `""` with its 20 nearest neighbours at exit 0."""
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
        called: list[object] = []
        monkeypatch.setattr(
            search_cmd, "svc_search", lambda *a, **kw: called.append(True) or {}
        )

        result = runner.invoke(search_cmd.app, ["", "--json"])

        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert set(payload) == {"error"}
        assert "Search query is empty" in payload["error"]
        assert "documents" not in payload
        assert called == []

    def test_human_blank_query_prints_no_best_match(self, monkeypatch):
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)

        result = runner.invoke(search_cmd.app, ["   "])

        assert result.exit_code != 0
        assert "Search query is empty" in result.stdout
        assert "Best Matched Search Result" not in result.stdout


class TestIsContentFree:
    """Unit tests for the content-free filename-chunk helper (M1)."""

    def test_content_matches_full_doc_id_is_content_free(self):
        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="src/auth.py",
            path="/p",
            chunk={"score": 0.1, "content": {"indexedData": "src/auth.py"}},
        )
        assert search_render._is_content_free(chunk_info) is True

    def test_content_matches_basename_only_is_content_free(self):
        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="src/nested/auth.py",
            path="/p",
            chunk={"score": 0.1, "content": {"indexedData": "auth.py"}},
        )
        assert search_render._is_content_free(chunk_info) is True

    def test_real_content_is_not_content_free(self):
        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="src/auth.py",
            path="/p",
            chunk={
                "score": 0.1,
                "content": {"indexedData": "def authenticate(): ..."},
            },
        )
        assert search_render._is_content_free(chunk_info) is False

    def test_missing_content_key_is_not_content_free(self):
        """No 'content' key at all (matched-chunk content not requested) —
        behavior must be unchanged, so this does NOT count as content-free."""
        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="src/auth.py",
            path="/p",
            chunk={"score": 0.1},
        )
        assert search_render._is_content_free(chunk_info) is False

    def test_empty_indexed_data_string_is_content_free(self):
        """A present-but-empty indexedData string has nothing useful to show
        as an excerpt, so it counts as content-free (unlike genuinely MISSING
        content, which is left unchanged — see the tests below)."""
        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="src/auth.py",
            path="/p",
            chunk={"score": 0.1, "content": {"indexedData": ""}},
        )
        assert search_render._is_content_free(chunk_info) is True

    def test_indexed_data_key_present_but_none_is_not_content_free(self):
        """indexedData explicitly None (key present, value None) is treated
        as MISSING content — behavior must be unchanged, not content-free."""
        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="src/auth.py",
            path="/p",
            chunk={"score": 0.1, "content": {"indexedData": None}},
        )
        assert search_render._is_content_free(chunk_info) is False

    def test_content_dict_missing_indexed_data_key_is_not_content_free(self):
        """A 'content' dict that doesn't carry an 'indexedData' key at all is
        MISSING content — behavior must be unchanged, not content-free."""
        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="src/auth.py",
            path="/p",
            chunk={"score": 0.1, "content": {"metadata": {}}},
        )
        assert search_render._is_content_free(chunk_info) is False

    def test_non_dict_content_is_not_content_free(self):
        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="src/auth.py",
            path="/p",
            chunk={"score": 0.1, "content": "plain string"},
        )
        assert search_render._is_content_free(chunk_info) is False


class TestNameMatchKeepsItsDocument:
    """A document whose only match is its own name is a real hit (#427).

    The identity chunk is filtered out of the card view so a filename never
    leads a document's own passages — but that filter must not delete a whole
    document the payload returned. Measured on the dogfood scope: the query
    "abstention floor" listed `tests/system/test_v2_abstention_floor.py` at
    `0.6125` by name, and the card view dropped it while `--compact` printed it
    first and `--json` counted it.
    """

    RESULTS: Dict[str, Any] = {
        "code": {
            "scoreKind": "l2_squared",
            "results": [
                {
                    "id": "docs/abstention.md",
                    "matchedChunks": [
                        {
                            "score": 0.9,
                            "content": {"indexedData": "The floor is 0.45."},
                        },
                        {
                            "score": 0.1,
                            "content": {"indexedData": "docs/abstention.md"},
                        },
                    ],
                },
                {
                    "id": "test_abstention_floor.py",
                    "matchedChunks": [
                        {
                            "score": 0.6,
                            "content": {"indexedData": "test_abstention_floor.py"},
                        }
                    ],
                },
            ],
        }
    }

    def test_document_matched_only_by_name_keeps_a_row(self):
        """The name match is ranked (rel 0.70 vs 0.55) and never dropped."""
        ranked = search_render._ranked_hits(self.RESULTS, documents=False)

        assert [hit["doc_id"] for hit in ranked] == [
            "test_abstention_floor.py",
            "docs/abstention.md",
        ]

    def test_heading_counts_the_hits_the_payload_returned(self, monkeypatch):
        """Two documents with a passage each are two hits, not one."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            outputs.append(" ".join(str(a) for a in args))

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        search_render.format_search_results("abstention floor", results=self.RESULTS)

        joined = "\n".join(outputs)
        assert "2 hits across 1 collection" in joined
        assert "Matched by document name" in joined


class TestFormatSearchResults:
    """Tests for the search result formatting helpers."""

    def test_format_search_results_no_results_prints_warning(self, monkeypatch):
        """If no results are present, print_warning should be called."""
        from unittest.mock import patch

        monkeypatch.setattr(search_render, "console", Console(width=120))

        with patch.object(search_render, "print_warning") as mock_warn:
            search_render.format_search_results("query", results={})
            mock_warn.assert_called_once()
            assert "No results found" in mock_warn.call_args[0][0]

    def test_format_search_results_skips_error_collections_and_uses_scores(
        self, monkeypatch
    ) -> None:
        """Collections with errors are excluded from chunk ranking (best chunk
        still chosen by score across the surviving collections), but the
        failure itself must be surfaced, not silently dropped (foundation/6
        E10, CLI twin of the MCP formatting bug)."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        # Two collections: one with an error, one with results
        results: Dict[str, Any] = {
            "error-collection": {"error": "index unavailable"},
            "ok-collection": {
                "results": [
                    {
                        "id": "doc1",
                        "path": "/path/doc1",
                        "matchedChunks": [
                            {
                                "id": "c1",
                                "score": 0.4,
                                "content": {"indexedData": "chunk1"},
                            },
                            {
                                "id": "c2",
                                "score": 0.2,
                                "content": {"indexedData": "chunk2"},
                            },
                        ],
                    }
                ]
            },
        }

        with patch.object(search_render, "print_error") as mock_error:
            search_render.format_search_results("query", results=results, limit=5)

        # We at least expect the header for the best match section and no crash
        joined = "\n".join(outputs)
        assert "2 hits across 1 collection" in joined
        # Detailed Rich rendering of chunks is handled by components and not
        # asserted here to avoid coupling tests to layout details.

        # The failed collection must reach the user instead of vanishing.
        mock_error.assert_called_once()
        error_message = mock_error.call_args[0][0]
        assert "error-collection" in error_message
        assert "index unavailable" in error_message

    def test_format_search_results_v2_cosine_scorekind_sorts_best_first(
        self, monkeypatch
    ):
        """R13/R11 (v2 side): a collection recording ``scoreKind: cosine``
        (higher is better) must show its BEST (highest-score) chunk as the
        top result, not the lowest — the CLI twin of the MCP formatting fix.
        A v1 collection (no 'scoreKind' key) keeps the existing ascending
        sort byte-identical (R6)."""
        results: Dict[str, Any] = {
            "v2-coll": {
                "scoreKind": "cosine",
                "results": [
                    {
                        "id": "worst",
                        "matchedChunks": [
                            {"score": 0.02, "content": {"indexedData": "low"}}
                        ],
                    },
                    {
                        "id": "best",
                        "matchedChunks": [
                            {"score": 0.91, "content": {"indexedData": "high"}}
                        ],
                    },
                ],
            }
        }

        ranked = search_render._ranked_hits(results, documents=False)

        assert ranked[0]["doc_id"] == "best"

    def test_mixed_engines_rank_on_unified_relevance(self, monkeypatch):
        """R11 (CLI): with BOTH engines merged, chunks rank on one comparable
        measure — cosine, v1's squared-L2 mapped ``sim = 1 - d²/2`` — so a
        better v2 hit outranks a worse v1 hit AND a truly-better v1 hit still
        leads (not 'v2 always first')."""
        results: Dict[str, Any] = {
            "v1-coll": {
                "results": [
                    {
                        "id": "v1-strong",
                        "matchedChunks": [
                            {"score": 0.1, "content": {"indexedData": "a"}}
                        ],
                    },
                    {
                        "id": "v1-weak",
                        "matchedChunks": [
                            {"score": 1.6, "content": {"indexedData": "b"}}
                        ],
                    },
                ]
            },
            "v2-coll": {
                "scoreKind": "cosine",
                "results": [
                    {
                        "id": "v2-strong",
                        "matchedChunks": [
                            {"score": 0.9, "content": {"indexedData": "c"}}
                        ],
                    },
                    {
                        "id": "v2-weak",
                        "matchedChunks": [
                            {"score": 0.4, "content": {"indexedData": "d"}}
                        ],
                    },
                ],
            },
        }

        ranked = search_render._ranked_hits(results, documents=False)

        # relevances: v1-strong .95 > v2-strong .90 > v2-weak .40 > v1-weak .20
        assert [hit["doc_id"] for hit in ranked] == [
            "v1-strong",
            "v2-strong",
            "v2-weak",
            "v1-weak",
        ]

    def test_v1_only_keeps_ascending_raw_score_order(self, monkeypatch):
        """R6 (CLI): a v1-only view (no scoreKind anywhere) keeps the EXACT
        pre-feature ascending raw-distance order — unchanged by the R11 work."""
        results: Dict[str, Any] = {
            "v1-coll": {
                "results": [
                    {
                        "id": "worst",
                        "matchedChunks": [
                            {"score": 3.0, "content": {"indexedData": "a"}}
                        ],
                    },
                    {
                        "id": "best",
                        "matchedChunks": [
                            {"score": 0.1, "content": {"indexedData": "b"}}
                        ],
                    },
                    {
                        "id": "mid",
                        "matchedChunks": [
                            {"score": 1.0, "content": {"indexedData": "c"}}
                        ],
                    },
                ]
            }
        }

        ranked = search_render._ranked_hits(results, documents=False)

        assert [hit["doc_id"] for hit in ranked] == ["best", "mid", "worst"]

    def test_mixed_engines_show_one_unified_number(self, monkeypatch):
        """The displayed relevance is comparable across the two engines."""
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "v1-coll": {
                "results": [
                    {
                        "id": "v1-doc",
                        "matchedChunks": [
                            {"score": 0.4, "content": {"indexedData": "v1 text"}}
                        ],
                    }
                ]
            },
            "v2-coll": {
                "scoreKind": "cosine",
                "results": [
                    {
                        "id": "v2-doc",
                        "matchedChunks": [
                            {"score": 0.5, "content": {"indexedData": "v2 text"}}
                        ],
                    }
                ],
            },
        }

        search_render.format_search_results("query", results=results, limit=5)

        text = record_console.export_text()
        assert "rel 0.8000" in text
        # One number per hit: the raw engine score waits for --verbose (#429).
        assert "Score" not in text
        # v1-doc (top): raw score 0.4 -> unified relevance 1 - 0.4/2 = 0.8000
        assert "0.8000" in text
        assert "0.4000" not in text

    def test_v1_only_shows_one_number_unless_verbose(self, monkeypatch):
        """A v1 hit shows its relevance; the raw distance needs --verbose.

        ``rel 0.8000`` and ``Score 0.4000`` are two scales with opposite
        directions (1 - d^2/2 vs d^2), so printing both invites reading the
        distance as a quality number. The default view prints the one the
        relevance floor actually compares.
        """
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "v1-coll": {
                "results": [
                    {
                        "id": "v1-doc",
                        "matchedChunks": [
                            {"score": 0.4, "content": {"indexedData": "v1 text"}}
                        ],
                    }
                ]
            }
        }

        search_render.format_search_results("query", results=results, limit=5)

        text = record_console.export_text()
        assert "rel 0.8000" in text
        assert "Score 0.4000" not in text

        search_render.format_search_results(
            "query", results=results, limit=5, verbose=True
        )

        verbose_text = record_console.export_text()
        # Verbose keeps the raw number — and names its scale.
        assert "Score 0.4000 (l2_squared)" in verbose_text

    def test_later_hits_use_unified_relevance(self, monkeypatch):
        """Subsequent hits use the same score scale as the first."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            outputs.append(" ".join(str(a) for a in args))

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        results: Dict[str, Any] = {
            "v1-coll": {
                "results": [
                    {
                        "id": "v1-a",
                        "matchedChunks": [
                            {"score": 0.4, "content": {"indexedData": "a"}}
                        ],
                    },
                    {
                        "id": "v1-b",
                        "matchedChunks": [
                            {"score": 1.0, "content": {"indexedData": "b"}}
                        ],
                    },
                ]
            },
            "v2-coll": {
                "scoreKind": "cosine",
                "results": [
                    {
                        "id": "v2-a",
                        "matchedChunks": [
                            {"score": 0.3, "content": {"indexedData": "c"}}
                        ],
                    }
                ],
            },
        }

        search_render.format_search_results("query", results=results, limit=5)

        # Order: v1-a (rel .8, top card) > v1-b (rel .5) > v2-a (rel .3).
        v1_b_line = next(line for line in outputs if "v1-b" in line)
        v2_a_line = next(line for line in outputs if "v2-a" in line)
        assert "rel 0.5000" in v1_b_line
        assert not any(
            "Score 1.0000" in line for line in outputs
        )  # raw waits for --verbose
        assert "rel 0.3000" in v2_a_line
        assert "0.3000" in v2_a_line  # v2 raw score IS its relevance

    def test_v1_only_later_hits_show_relevance(self, monkeypatch):
        """The grid shows comparable relevance throughout a v1 collection."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            outputs.append(" ".join(str(a) for a in args))

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        results: Dict[str, Any] = {
            "v1-coll": {
                "results": [
                    {
                        "id": "v1-a",
                        "matchedChunks": [
                            {"score": 0.4, "content": {"indexedData": "a"}}
                        ],
                    },
                    {
                        "id": "v1-b",
                        "matchedChunks": [
                            {"score": 1.0, "content": {"indexedData": "b"}}
                        ],
                    },
                ]
            }
        }

        search_render.format_search_results("query", results=results, limit=5)

        joined = "\n".join(outputs)
        assert "rel " in joined

    def test_freshness_advisory_prints_the_verdict_words(self, monkeypatch):
        """#146 slice 1: the search advisory is the inspect verdict, verbatim."""
        warnings: List[str] = []
        monkeypatch.setattr(search_render, "print_warning", warnings.append)
        monkeypatch.setattr(search_render.console, "print", lambda *a, **k: None)
        summary = "stale — 2 files changed since commit abc1234"
        results: Dict[str, Any] = {
            "docs": {
                "scoreKind": "cosine",
                "results": [],
                "freshness": {"status": "stale", "summary": summary},
            }
        }

        search_render.format_search_results("query", results=results, limit=5)

        assert warnings[0] == f"docs: {summary}"

    def test_format_search_results_compact_handles_no_results(
        self, monkeypatch, capsys
    ):
        """Compact formatter should also show a friendly message when empty."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        search_render.format_search_results_compact("query", results={})

        assert "No results found" in capsys.readouterr().out

    def test_compact_lists_documents_and_counts_collections(self, monkeypatch):
        """List document names and the measured total of collections."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        results: Dict[str, Any] = {
            "coll1": {"results": [{"id": "a"}, {"id": "b"}]},
            "coll2": {"results": [{"id": "c"}]},
        }

        # Call the internal helper to keep behavior focused
        search_render.format_search_results_compact("query", results, limit=10)

        joined = "\n".join(outputs)
        # Should mention collections and correct counts
        assert "coll1" in joined
        assert "coll1 / a" in joined and "coll1 / b" in joined
        assert "coll2" in joined
        assert "coll2 / c" in joined
        # And a summary line
        assert "documents across" in joined

    def test_format_search_results_no_content_calls_compact(self, monkeypatch):
        """show_content=False should use the compact display path."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        results: Dict[str, Any] = {
            "coll1": {"results": [{"id": "doc1"}]},
        }

        search_render.format_search_results(
            "query", results=results, show_content=False
        )

        joined = "\n".join(outputs)
        # The compact path should list the collection
        assert "coll1" in joined

    def test_passage_preserves_string_content(self, monkeypatch):
        """A chunk may contain plain text instead of a content mapping."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            outputs.append(str(args))

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="doc1",
            path="/p",
            chunk={"score": 0.1, "content": "plain string content"},
        )
        # Should not raise even with string content
        search_render.format_search_results(
            "q",
            {
                "col": {
                    "results": [{"id": "doc1", "matchedChunks": [chunk_info["chunk"]]}]
                }
            },
        )
        assert any("plain string content" in row for row in outputs)

    def test_passage_preserves_unknown_score(self, monkeypatch):
        """An unparseable score is reported honestly, never as a bare value.

        It cannot produce a relevance, so the default view says ``rel n/a``;
        the raw string is retained in the ``--verbose`` view, where the number
        is not competing with a scale it does not share.
        """
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        chunk_info = search_render.ChunkInfo(
            collection="col",
            doc_id="doc1",
            path="/p",
            chunk={"score": "high", "content": {"indexedData": "text"}},
        )
        search_render.format_search_results(
            "q",
            {
                "col": {
                    "results": [{"id": "doc1", "matchedChunks": [chunk_info["chunk"]]}]
                }
            },
        )

        joined = "\n".join(outputs)
        assert "col" in joined
        assert "rel n/a" in joined
        assert "high" not in joined

        search_render.format_search_results(
            "q",
            {
                "col": {
                    "results": [{"id": "doc1", "matchedChunks": [chunk_info["chunk"]]}]
                }
            },
            verbose=True,
        )

        assert "high" in "\n".join(outputs)

    def test_show_all_results_compact_skips_empty_but_surfaces_errors(
        self, monkeypatch
    ):
        """Empty (no-match) collections stay silently skipped, but a failed
        collection must be surfaced — not reported as a bare "no results"
        (foundation/6 E10, CLI twin of the MCP formatting bug)."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        with patch.object(search_render, "print_error") as mock_error:
            results: Dict[str, Any] = {
                "error-coll": {"error": "unavailable"},
                "empty-coll": {"results": []},
            }
            search_render.format_search_results_compact("query", results, limit=10)

        # The failed collection is reported via print_error, naming both the
        # collection and the underlying error.
        mock_error.assert_called_once()
        error_message = mock_error.call_args[0][0]
        assert "error-coll" in error_message
        assert "unavailable" in error_message

        joined = "\n".join(outputs)
        # empty-coll has no matches — stays silent, not a failure.
        assert "empty-coll" not in joined
        # A real failure must not be reported as a soft "no results found".
        assert "No results found" not in joined

    def test_top_result_skips_content_free_filename_chunk_for_real_content(
        self, monkeypatch
    ):
        """M1: chunk_number 0 is just the document's filename (e.g.
        'auth.py'), which can out-score real content for NL queries. The
        highlighted 'Best Matched' excerpt must skip such a content-free
        top-ranked chunk and show the next-best chunk with real content
        instead."""
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "coll1": {
                "results": [
                    {
                        "id": "src/auth_module.py",
                        "matchedChunks": [
                            {
                                "score": 0.1,
                                "content": {"indexedData": "src/auth_module.py"},
                            },
                            {
                                "score": 0.3,
                                "content": {
                                    "indexedData": "AUTH_MARKER: def authenticate(user, pw): ..."
                                },
                            },
                        ],
                    }
                ]
            }
        }

        search_render.format_search_results("query", results=results, limit=5)

        text = record_console.export_text()
        assert "AUTH_MARKER" in text
        # The excerpt panel body itself (not just the Document meta row)
        # must carry the real-content marker.
        excerpt_start = text.index("⌜\n")
        assert "AUTH_MARKER" in text[excerpt_start:]

    def test_top_result_falls_back_to_first_chunk_when_all_content_free(
        self, monkeypatch
    ):
        """If every candidate chunk is content-free (all filename-only), fall
        back to all_chunks[0] exactly as before the fix."""
        results: Dict[str, Any] = {
            "coll1": {
                "results": [
                    {
                        "id": "src/auth.py",
                        "matchedChunks": [
                            {"score": 0.1, "content": {"indexedData": "src/auth.py"}},
                            {"score": 0.3, "content": {"indexedData": "auth.py"}},
                        ],
                    }
                ]
            }
        }

        ranked = search_render._ranked_hits(results, documents=False)

        # Both candidates are content-free -> fall back to all_chunks[0]
        # (the first-ranked chunk, score 0.1).
        assert ranked[0]["chunk"]["score"] == 0.1

    def test_top_result_unchanged_when_content_absent(self, monkeypatch):
        """When matched-chunk content wasn't requested (no 'content' key at
        all), selection must be unchanged — still all_chunks[0] — since
        there's nothing to compare against the filename."""
        results: Dict[str, Any] = {
            "coll1": {
                "results": [
                    {
                        "id": "src/auth.py",
                        "matchedChunks": [
                            {"score": 0.1},  # no content key at all
                            {"score": 0.3, "content": {"indexedData": "real text"}},
                        ],
                    }
                ]
            }
        }

        ranked = search_render._ranked_hits(results, documents=False)

        assert ranked[0]["chunk"]["score"] == 0.1

    def test_other_matches_excludes_promoted_top(self, monkeypatch):
        """When a content-free #1 chunk causes some all_chunks[k] (k>=1) to
        be promoted to the highlighted top, "Other Matches" must NOT also
        show that same chunk — it must be excluded (by identity), not just a
        positional all_chunks[1:5] slice, which would duplicate it. "Other
        Matches" must also draw from the same content-free-filtered pool as
        the top pick (R5), so the content-free chunk itself never leaks into
        Other Matches either."""
        results: Dict[str, Any] = {
            "coll1": {
                "results": [
                    {
                        "id": "src/auth.py",
                        "matchedChunks": [
                            {"score": 0.1, "content": {"indexedData": "src/auth.py"}},
                            {
                                "score": 0.3,
                                "content": {"indexedData": "real content b"},
                            },
                            {
                                "score": 0.5,
                                "content": {"indexedData": "real content c"},
                            },
                        ],
                    }
                ]
            }
        }

        ranked = search_render._ranked_hits(results, documents=False)

        # all_chunks[0] (score 0.1) is content-free, so all_chunks[1] (score
        # 0.3) is promoted to the highlighted top. "Other Matches" must draw
        # from the SAME content-free-filtered pool as the top pick (R5), so
        # the content-free 0.1 chunk must never leak into either section —
        # only the remaining real-content chunk, 0.5, should show.
        assert [hit["chunk"]["score"] for hit in ranked[1:]] == [0.5]

    def test_other_matches_falls_back_to_all_chunks_when_all_content_free(
        self, monkeypatch
    ):
        """R5: when every chunk is content-free, "Other Matches" falls back
        to the unfiltered ``all_chunks`` pool (same fallback as the top
        pick) instead of ending up empty."""
        results: Dict[str, Any] = {
            "coll1": {
                "results": [
                    {
                        "id": "src/auth.py",
                        "matchedChunks": [
                            {"score": 0.1, "content": {"indexedData": "src/auth.py"}},
                            {"score": 0.3, "content": {"indexedData": "auth.py"}},
                        ],
                    }
                ]
            }
        }

        ranked = search_render._ranked_hits(results, documents=False)

        # Both chunks are content-free -> top falls back to all_chunks[0]
        # (score 0.1); "Other Matches" must fall back the same way and still
        # show the remaining chunk (score 0.3), not come up empty.
        assert [hit["chunk"]["score"] for hit in ranked[1:]] == [0.3]

    def test_rerank_score_kind_labels_top_result_score(self, monkeypatch):
        """R6: a result with scoreKind 'rerank' renders a distinguishing
        label on the rendered score, not indistinguishable from cosine.

        The raw number and its label are a ``--verbose`` view (#429).
        """
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "rerank-coll": {
                "scoreKind": "rerank",
                "results": [
                    {
                        "id": "rerank-doc",
                        "matchedChunks": [
                            {"score": 6.27, "content": {"indexedData": "real text"}}
                        ],
                    }
                ],
            }
        }

        search_render.format_search_results(
            "query", results=results, limit=5, verbose=True
        )

        text = record_console.export_text()
        assert "6.2700 (rerank)" in text
        assert "(cosine)" not in text

    def test_cosine_score_kind_labels_compact_match_score(self, monkeypatch):
        """R6: a result with scoreKind 'cosine' renders its own label on the
        compact "Other Matches" score, not mislabeled as rerank.

        The raw score is a ``--verbose`` view (#429), so the label is asserted
        there — the place a reader can see the number together with its scale.
        """
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            outputs.append(" ".join(str(a) for a in args))

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        results: Dict[str, Any] = {
            "cosine-coll": {
                "scoreKind": "cosine",
                "results": [
                    {
                        "id": "doc-a",
                        "matchedChunks": [
                            {"score": 0.9, "content": {"indexedData": "best"}}
                        ],
                    },
                    {
                        "id": "doc-b",
                        "matchedChunks": [
                            {"score": 0.3, "content": {"indexedData": "second"}}
                        ],
                    },
                ],
            }
        }

        search_render.format_search_results("query", results=results, limit=5)

        doc_b_line = next(line for line in outputs if "doc-b" in line)
        assert "rel 0.3000" in doc_b_line
        assert not any("Score 0.3000" in line for line in outputs)

        verbose_outputs: List[str] = []

        def fake_verbose_print(*args, **kwargs):
            verbose_outputs.append(" ".join(str(a) for a in args))

        monkeypatch.setattr(search_render.console, "print", fake_verbose_print)
        search_render.format_search_results(
            "query", results=results, limit=5, verbose=True
        )

        assert any("Score 0.3000 (cosine)" in line for line in verbose_outputs)
        assert not any("(rerank)" in line for line in verbose_outputs)

    def test_rerank_and_cosine_score_kind_labels_not_cross_confused(self, monkeypatch):
        """R6: with a rerank collection and a cosine collection both present,
        each rendered score keeps its own label — a rerank score is never
        rendered with the cosine label, and vice versa."""
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "rerank-coll": {
                "scoreKind": "rerank",
                "results": [
                    {
                        "id": "rerank-doc",
                        "matchedChunks": [
                            {"score": 6.27, "content": {"indexedData": "rerank text"}}
                        ],
                    }
                ],
            },
            "cosine-coll": {
                "scoreKind": "cosine",
                "results": [
                    {
                        "id": "cosine-doc",
                        "matchedChunks": [
                            {"score": 0.5, "content": {"indexedData": "cosine text"}}
                        ],
                    }
                ],
            },
        }

        search_render.format_search_results(
            "query", results=results, limit=5, verbose=True
        )

        text = record_console.export_text()
        split_at = text.index("⌟\n") + 2
        top_section = text[:split_at]
        others_section = text[split_at:]

        assert "(rerank)" in top_section
        assert "(cosine)" not in top_section
        assert "(cosine)" in others_section
        assert "(rerank)" not in others_section

    def test_v1_only_score_has_no_scale_label(self, monkeypatch):
        """R6: a v1-only search (no scoreKind anywhere) must not grow a
        scale label — score_kind_by_collection stays empty for it, so the
        label code must handle a missing/None scoreKind gracefully."""
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "v1-coll": {
                "results": [
                    {
                        "id": "v1-doc",
                        "matchedChunks": [
                            {"score": 0.4, "content": {"indexedData": "v1 text"}}
                        ],
                    }
                ]
            }
        }

        search_render.format_search_results("query", results=results, limit=5)

        text = record_console.export_text()
        assert "(cosine)" not in text
        assert "(rerank)" not in text

    def test_unsupported_score_kind_is_not_labeled_or_treated_higher_is_better(
        self, monkeypatch
    ):
        """R6: `V2Manifest.score_kind` is an unrestricted `str` — a malformed
        or future-versioned manifest could carry a value other than "cosine"/
        "rerank". That must never render as a trustworthy scale label, and
        must never be treated as higher-is-better (which would invert sort
        order for a scale nobody has actually validated) — it's dropped to
        the same "absent" state as a v1 collection instead.

        Two chunks with distinct scores prove the sort-order fallback, not
        just label suppression: if "some-future-kind" were (incorrectly)
        treated as higher-is-better, the 0.9-scored chunk would be promoted
        to Top Result. Treated as absent (v1-style ascending raw score, the
        correct behavior), the lower-scored 0.4 chunk is promoted instead.
        """
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "future-coll": {
                "scoreKind": "some-future-kind",
                "results": [
                    {
                        "id": "future-doc",
                        "matchedChunks": [
                            {
                                "score": 0.4,
                                "content": {"indexedData": "lower score text"},
                            },
                            {
                                "score": 0.9,
                                "content": {"indexedData": "higher score text"},
                            },
                        ],
                    }
                ],
            }
        }

        search_render.format_search_results(
            "query", results=results, limit=5, verbose=True
        )

        text = record_console.export_text()
        assert "(some-future-kind)" not in text
        assert "(cosine)" not in text
        assert "(rerank)" not in text

        split_at = text.index("⌟\n") + 2
        top_section = text[:split_at]
        others_section = text[split_at:]
        assert "lower score text" in top_section
        assert "higher score text" not in top_section
        assert "0.9000" in others_section
        assert "0.4000" not in others_section

    def test_compact_view_labels_rerank_score_kind(self, monkeypatch):
        """The compact view preserves the raw rerank score and scale on demand."""
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "rerank-coll": {
                "scoreKind": "rerank",
                "results": [{"id": "rerank-doc", "score": 6.27}],
            }
        }

        search_render.format_search_results_compact(
            "query", results=results, limit=10, verbose=True
        )

        text = record_console.export_text()
        assert "6.2700 (rerank)" in text
        assert "(cosine)" not in text

    def test_compact_view_labels_cosine_score_kind(self, monkeypatch):
        """R6 (final-review I4): the cosine label is not cross-confused with
        rerank on the `--compact` path either."""
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "cosine-coll": {
                "scoreKind": "cosine",
                "results": [{"id": "cosine-doc", "score": 0.3}],
            }
        }

        search_render.format_search_results_compact(
            "query", results=results, limit=10, verbose=True
        )

        text = record_console.export_text()
        assert "0.3000 (cosine)" in text
        assert "(rerank)" not in text

    def test_verbose_compact_identifies_raw_v1_distance(self, monkeypatch):
        """Verbose output identifies the distance behind the relevance meter."""
        from rich.console import Console

        record_console = Console(record=True, width=100, no_color=True)
        monkeypatch.setattr(search_render, "console", record_console)

        results: Dict[str, Any] = {
            "v1-coll": {"results": [{"id": "v1-doc", "score": 0.75}]},
        }

        search_render.format_search_results_compact(
            "query", results=results, limit=10, verbose=True
        )

        text = record_console.export_text()
        assert "v1-doc" in text and "0.7500 (l2_squared)" in text
        assert "(cosine)" not in text
        assert "(rerank)" not in text

    def test_format_search_results_compact_with_results(self, monkeypatch):
        """format_search_results_compact should list docs with scores and show total."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        results: Dict[str, Any] = {
            "coll1": {
                "results": [
                    {"id": "doc-a", "score": 0.75},
                    {"id": "doc-b"},  # no score
                ]
            },
        }
        search_render.format_search_results_compact("query", results=results, limit=10)

        joined = "\n".join(outputs)
        assert "coll1" in joined
        assert "doc-a" in joined
        assert "doc-b" in joined
        assert "rel 0.6250" in joined
        assert "documents across" in joined


class TestSearchCommandExecution:
    """Tests covering the search command's execution loop."""

    def _make_status(self, name: str):
        """Return a minimal mock status object."""
        from unittest.mock import Mock

        s = Mock()
        s.name = name
        s.indexers = ["default"]
        return s

    def test_search_named_collection_unavailable_exits_nonzero(self, monkeypatch):
        """A named collection whose status has no indexers (corrupt/unavailable)
        is a failed request, not a soft no-op — it must exit non-zero rather
        than the 0 a "search all, none searchable" fleet gets (foundation/6
        E1 same-theme gap)."""
        from unittest.mock import Mock

        broken_status = Mock()
        broken_status.name = "broken"
        broken_status.indexers = []  # no indexers => unavailable/corrupt

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [broken_status])
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)

        result = runner.invoke(search_cmd.app, ["my-query", "--collection", "broken"])

        assert result.exit_code != 0
        assert "No searchable collections available" in result.stdout

    def test_search_simple_named_collection_unavailable_exits_nonzero(
        self, monkeypatch
    ):
        """Same as above, but through the --simple-output JSON envelope path."""
        from unittest.mock import Mock

        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        broken_status = Mock()
        broken_status.name = "broken"
        broken_status.indexers = []

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [broken_status])
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)

        set_simple_output(True)
        try:
            result = runner.invoke(
                search_cmd.app, ["my-query", "--collection", "broken"]
            )

            assert result.exit_code != 0
            assert '"error": "No searchable collections available"' in result.stdout
        finally:
            reset_simple_output()

    def test_search_simple_unsearchable_collection_keeps_stdout_parseable(
        self, monkeypatch
    ):
        """The skip notice must not pollute machine stdout.

        A named collection that is present but has no indexers used to print a
        Rich panel to stdout *before* the JSON body, so `indexed search --json`
        was not parseable in exactly the case an agent is most likely to hit.
        The notice now goes to stderr, like the --rerank notice.
        """
        from unittest.mock import Mock

        broken_status = Mock()
        broken_status.name = "broken"
        broken_status.indexers = []

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [broken_status])
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)

        result = runner.invoke(
            search_cmd.app, ["my-query", "--collection", "broken", "--json"]
        )

        assert result.exit_code == 1
        assert json.loads(result.stdout) == {
            "error": "No searchable collections available"
        }
        assert "unavailable, skipping" in result.stderr

    def test_search_json_retains_skipped_collection_error(self, monkeypatch):
        good = self._make_status("good")
        good.source_type = "localFiles"
        broken = self._make_status("broken")
        broken.indexers = []
        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [good, broken])
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(
            search_cmd, "svc_search", lambda *a, **kw: {"good": {"results": []}}
        )

        result = runner.invoke(search_cmd.app, ["my-query", "--json"])

        assert result.exit_code == 0
        payload = json.loads(result.stdout)
        assert payload["collections"] == ["good"]
        # One failure, one wording: the source record and the flat error list
        # (and stderr) carry the same sentence (#340).
        error = payload["collection_errors"][0]["error"]
        assert payload["collection_errors"] == [
            {"collection": "broken", "error": error}
        ]
        assert "no usable index" in error
        assert payload["sources"][1] == {
            "collection": "broken",
            "status": "unusable",
            "error": error,
        }
        assert error in result.stderr

    def test_search_all_collections_runs_and_formats(self, monkeypatch):
        """Searching all collections should call svc_search and display results."""
        from unittest.mock import Mock, MagicMock

        statuses = [self._make_status("col1"), self._make_status("col2")]

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)

        fake_source_config = Mock()
        monkeypatch.setattr(
            search_cmd,
            "SourceConfig",
            lambda **kw: fake_source_config,
        )

        search_results: Dict[str, Any] = {
            "col1": {"results": []},
            "col2": {"results": []},
        }

        def fake_svc_search(
            query,
            configs,
            max_docs,
            max_chunks,
            include_matched_chunks,
            score_threshold=None,
            collections_path=None,
            presentation_floor=None,
        ):
            return search_results

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        # Mock create_phased_progress as a context manager returning a mock with start/finish_phase
        phased_mock = MagicMock()
        phased_mock.__enter__ = Mock(return_value=phased_mock)
        phased_mock.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(
            search_cmd, "create_phased_progress", lambda **kw: phased_mock
        )

        result = runner.invoke(search_cmd.app, ["my-query"])

        assert result.exit_code == 0
        assert phased_mock.start_phase.call_args.args[0].startswith(
            "Searching 2 collections"
        )

    def test_search_specific_collection_compact_output(self, monkeypatch):
        """--compact prints one number per hit; --verbose adds the raw rerank score."""
        from unittest.mock import Mock, MagicMock

        statuses = [self._make_status("myCol")]

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
        monkeypatch.setattr(search_render, "console", Console(width=80))

        fake_source_config = Mock()
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: fake_source_config)

        def fake_svc_search(
            query,
            configs,
            max_docs,
            max_chunks,
            include_matched_chunks,
            score_threshold=None,
            collections_path=None,
            presentation_floor=None,
        ):
            return {
                "myCol": {
                    "scoreKind": "rerank",
                    "results": [{"id": "d1", "score": 2.5}],
                }
            }

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        phased_mock = MagicMock()
        phased_mock.__enter__ = Mock(return_value=phased_mock)
        phased_mock.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(
            search_cmd, "create_phased_progress", lambda **kw: phased_mock
        )

        result = runner.invoke(
            search_cmd.app,
            ["my-query", "--collection", "myCol", "--compact", "--min-relevance", "0"],
        )

        assert result.exit_code == 0
        assert "rel 0.9241" in result.stdout
        assert "2.5000 (rerank)" not in result.stdout

        verbose_result = runner.invoke(
            search_cmd.app,
            [
                "my-query",
                "--collection",
                "myCol",
                "--compact",
                "--verbose",
                "--min-relevance",
                "0",
            ],
        )

        assert verbose_result.exit_code == 0
        assert "2.5000 (rerank)" in verbose_result.stdout

    def test_verbose_search_skips_progress(self, monkeypatch):
        """Verbose searches run without a progress display."""
        from unittest.mock import Mock

        statuses = [self._make_status("col1")]

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: True)

        fake_source_config = Mock()
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: fake_source_config)

        def fake_svc_search(
            query,
            configs,
            max_docs,
            max_chunks,
            include_matched_chunks,
            score_threshold=None,
            collections_path=None,
            presentation_floor=None,
        ):
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        progress = Mock(side_effect=AssertionError("verbose search started a spinner"))
        monkeypatch.setattr(search_cmd, "create_phased_progress", progress)

        result = runner.invoke(search_cmd.app, ["my-query"])

        assert result.exit_code == 0

    def test_search_no_content_flag(self, monkeypatch):
        """--no-content flag should pass show_content=False to formatter."""
        from unittest.mock import Mock, MagicMock

        statuses = [self._make_status("col1")]

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)

        fake_source_config = Mock()
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: fake_source_config)

        def fake_svc_search(
            query,
            configs,
            max_docs,
            max_chunks,
            include_matched_chunks,
            score_threshold=None,
            collections_path=None,
            presentation_floor=None,
        ):
            return {"col1": {"results": [{"id": "d1"}]}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        phased_mock = MagicMock()
        phased_mock.__enter__ = Mock(return_value=phased_mock)
        phased_mock.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(
            search_cmd, "create_phased_progress", lambda **kw: phased_mock
        )

        result = runner.invoke(search_cmd.app, ["my-query", "--no-content"])

        assert result.exit_code == 0

    def test_search_simple_output_returns_llm_json(self, monkeypatch):
        """In simple output mode, search should return LLM-formatted JSON."""
        import json

        from unittest.mock import Mock

        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        statuses = [self._make_status("col1")]

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)

        fake_source_config = Mock()
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: fake_source_config)

        def fake_svc_search(
            query,
            configs,
            max_docs,
            max_chunks,
            include_matched_chunks,
            score_threshold=None,
            collections_path=None,
            presentation_floor=None,
        ):
            return {
                "col1": {
                    "results": [
                        {
                            "id": "doc1",
                            "url": "http://example.com/doc1",
                            "matchedChunks": [
                                {
                                    "chunkNumber": 0,
                                    "score": 0.3,
                                    "content": {"indexedData": "relevant text"},
                                },
                            ],
                        }
                    ]
                }
            }

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        set_simple_output(True)
        try:
            result = runner.invoke(search_cmd.app, ["my-query"])

            assert result.exit_code == 0
            parsed = json.loads(result.stdout)
            assert parsed["query"] == "my-query"
            assert parsed["schema"] == "indexed.search/1"
            assert parsed["counts"] == {"documents": 1, "hits": 1}
            doc = parsed["documents"][0]
            assert doc["collection"] == "col1"
            assert doc["hits"][0]["text"] == "relevant text"
        finally:
            reset_simple_output()

    def test_search_simple_output_no_collections(self, monkeypatch):
        """In simple output mode with no collections, should return JSON error."""
        import json

        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [])
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)

        set_simple_output(True)
        try:
            result = runner.invoke(search_cmd.app, ["my-query"])

            assert result.exit_code == 0
            parsed = json.loads(result.stdout)
            assert "error" in parsed
        finally:
            reset_simple_output()

    def test_search_simple_output_missing_collection(self, monkeypatch):
        """In simple output mode, a missing collection is reported as a JSON
        error envelope AND exits non-zero — a JSON error body must never look
        like success to a caller checking the exit code (foundation/6 E1)."""
        import json

        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [])
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)

        set_simple_output(True)
        try:
            result = runner.invoke(
                search_cmd.app, ["my-query", "--collection", "missing"]
            )

            assert result.exit_code != 0
            assert not isinstance(result.exception, IndexError)
            parsed = json.loads(result.stdout)
            assert "error" in parsed
            assert "missing" in parsed["error"]
        finally:
            reset_simple_output()


class TestSearchStatusMessages:
    """Tests verifying correct status/headline messages for search command."""

    def _make_status(self, name: str):
        from unittest.mock import Mock

        s = Mock()
        s.name = name
        s.indexers = ["default"]
        return s

    def test_search_phase_names_one_collection(self, monkeypatch):
        """A single search phase names the selected collection."""
        from unittest.mock import Mock

        statuses = [self._make_status("outline")]
        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: Mock())

        def fake_svc_search(
            query,
            configs,
            max_docs,
            max_chunks,
            include_matched_chunks,
            score_threshold=None,
            collections_path=None,
            presentation_floor=None,
        ):
            return {"outline": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        # FakePhased drops the title (like PlainPhasedProgress) and records the
        # start_phase labels — the regression surface for the plain-progress path.
        phase_labels: List[str] = []

        class FakePhased:
            def start_phase(self, label: str):
                phase_labels.append(label)

            def finish_phase(self, label: str, *, transient: bool):
                assert transient

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(
            search_cmd, "create_phased_progress", lambda **kw: FakePhased()
        )

        result = runner.invoke(search_cmd.app, ["my-query", "--collection", "outline"])

        assert result.exit_code == 0
        assert len(phase_labels) == 1
        headline, names = phase_labels[0].splitlines()
        assert headline == "Searching 1 collection…"
        assert names.strip() == "outline"

    def test_search_phase_names_all_selected_collections(self, monkeypatch):
        """One phase covers the whole cross-collection request."""
        from unittest.mock import Mock

        statuses = [self._make_status("col1"), self._make_status("col2")]
        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: Mock())

        def fake_svc_search(
            query,
            configs,
            max_docs,
            max_chunks,
            include_matched_chunks,
            score_threshold=None,
            collections_path=None,
            presentation_floor=None,
        ):
            return {"col1": {"results": []}, "col2": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        phase_labels: list = []

        class FakePhased:
            def start_phase(self, label: str):
                phase_labels.append(label)

            def finish_phase(self, label: str, *, transient: bool):
                assert transient

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(
            search_cmd, "create_phased_progress", lambda **kw: FakePhased()
        )

        result = runner.invoke(search_cmd.app, ["my-query"])

        assert result.exit_code == 0
        assert len(phase_labels) == 1
        assert phase_labels[0].splitlines()[0] == "Searching 2 collections…"
        assert any("col1" in lbl for lbl in phase_labels)
        assert any("col2" in lbl for lbl in phase_labels)

    def test_simple_output_no_status_lines(self, monkeypatch):
        """Simple (--simple) output mode must produce no status/headline lines."""
        import json
        from unittest.mock import Mock
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        statuses = [self._make_status("col1")]
        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: Mock())

        def fake_svc_search(
            query,
            configs,
            max_docs,
            max_chunks,
            include_matched_chunks,
            score_threshold=None,
            collections_path=None,
            presentation_floor=None,
        ):
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        set_simple_output(True)
        try:
            result = runner.invoke(search_cmd.app, ["my-query"])

            assert result.exit_code == 0
            # Output must be valid JSON — no status lines mixed in
            parsed = json.loads(result.stdout)
            assert "query" in parsed
        finally:
            reset_simple_output()


class TestRerankFlag:
    """Tests for --rerank/--no-rerank on `index search` (core-v2-discoverability/2)."""

    def _make_status(self, name: str):
        from unittest.mock import Mock

        s = Mock()
        s.name = name
        s.indexers = ["default"]
        return s

    def _wire_common(self, monkeypatch, statuses):
        from unittest.mock import Mock, MagicMock

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: Mock())

        phased_mock = MagicMock()
        phased_mock.__enter__ = Mock(return_value=phased_mock)
        phased_mock.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(
            search_cmd, "create_phased_progress", lambda **kw: phased_mock
        )

    def test_search_help_shows_rerank_flag(self):
        """`index search --help` documents --rerank/--no-rerank *and* names
        the config key it overrides.

        The key must be written unbracketed (like --limit's
        ``core.v1.search.max_docs``): Rich parses ``[core.v2.rerank]`` as a
        markup tag and silently drops it, so a flag-name-only assertion
        passed while the one fact this help text carries was missing from
        the rendered output."""
        result = runner.invoke(search_cmd.app, ["--help"])

        assert result.exit_code == 0
        # The rich highlighter can style adjacent characters of a flag name
        # as separate spans (observed on CI's runners, not locally) — strip
        # ANSI so the assertion checks logical content, not exact styling.
        clean = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
        assert "--rerank" in clean
        assert "--no-rerank" in clean
        assert "core.v2.rerank" in clean

    def test_flag_omitted_forwards_no_rerank_kwarg(self, monkeypatch):
        """No flag passed → identical to today: svc_search gets no 'rerank'
        kwarg at all (config alone decides, same as before this unit)."""
        self._wire_common(monkeypatch, [self._make_status("col1")])
        captured: Dict[str, Any] = {}

        def fake_svc_search(query, **kwargs):
            captured.update(kwargs)
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query"])

        assert result.exit_code == 0
        assert "rerank" not in captured

    def test_rerank_flag_on_v2_collection_forwards_true_and_no_hint(self, monkeypatch):
        """--rerank on a v2 collection forwards rerank=True to svc_search and
        prints no v1-no-effect hint (at least one searched collection is v2)."""
        self._wire_common(monkeypatch, [self._make_status("v2col")])
        monkeypatch.setattr(
            "indexed.core.versioning.detect_engine_version", lambda path: "2"
        )
        captured: Dict[str, Any] = {}

        def fake_svc_search(query, **kwargs):
            captured.update(kwargs)
            return {"v2col": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query", "--rerank"])

        assert result.exit_code == 0
        assert captured.get("rerank") is True
        assert "no effect" not in result.stdout

    def test_no_rerank_flag_forwards_false(self, monkeypatch):
        """--no-rerank explicitly forwards rerank=False (disables even a
        config with enabled=true) and never prints the no-effect hint."""
        self._wire_common(monkeypatch, [self._make_status("col1")])
        captured: Dict[str, Any] = {}

        def fake_svc_search(query, **kwargs):
            captured.update(kwargs)
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query", "--no-rerank"])

        assert result.exit_code == 0
        assert captured.get("rerank") is False
        assert "no effect" not in result.stdout

    def test_rerank_on_v1_only_search_prints_hint_and_does_not_crash(self, monkeypatch):
        """--rerank passed explicitly, all searched collections resolve to
        v1 → no crash, and a one-line hint is printed (never a silent
        no-op), resolved via detect_engine_version per searched collection."""
        self._wire_common(monkeypatch, [self._make_status("v1col")])
        monkeypatch.setattr(
            "indexed.core.versioning.detect_engine_version", lambda path: "1"
        )
        captured: Dict[str, Any] = {}

        def fake_svc_search(query, **kwargs):
            captured.update(kwargs)
            return {"v1col": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query", "--rerank"])

        assert result.exit_code == 0
        assert captured.get("rerank") is True
        assert "no effect" in result.stdout
        assert "v2-only" in result.stdout

    def test_rerank_v1_only_simple_output_stays_clean_json(self, monkeypatch):
        """--rerank on an all-v1 fleet under --simple-output must NOT print
        the Rich info panel: stdout there is a JSON envelope
        (simple_output.py's contract), so the hint would otherwise break
        json.loads() for any programmatic consumer (review finding #1)."""
        import json

        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        self._wire_common(monkeypatch, [self._make_status("v1col")])
        detect_calls: List[Any] = []
        monkeypatch.setattr(
            "indexed.core.versioning.detect_engine_version",
            lambda path: detect_calls.append(path) or "1",
        )

        def fake_svc_search(query, **kwargs):
            return {
                "v1col": {
                    "results": [
                        {
                            "id": "doc1",
                            "matchedChunks": [{"chunkNumber": 0, "score": 0.1}],
                        }
                    ]
                }
            }

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        set_simple_output(True)
        try:
            result = runner.invoke(search_cmd.app, ["my-query", "--rerank"])

            assert result.exit_code == 0
            # Must parse as JSON outright — a leaked info panel above the
            # JSON body would make this raise.
            parsed = json.loads(result.stdout)
            assert parsed["query"] == "my-query"
            # The hint text must be nowhere in stdout, not even alongside
            # valid JSON.
            assert "no effect" not in result.stdout
            # The all-v1-fleet check DOES still run in simple mode — the
            # notice is merely rerouted to stderr (R2: never a silent
            # no-op, on any surface), so detection must have happened.
            assert detect_calls
        finally:
            reset_simple_output()

    def test_rerank_v1_only_simple_output_emits_notice_on_stderr(self, monkeypatch):
        """R2's "never a silent no-op" holds for --simple-output too: the
        one-line notice is written to STDERR, keeping stdout a pure JSON
        envelope while the machine-readable surface — the one an agent or
        script is most likely to drive — still says the flag did nothing."""
        import json

        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        self._wire_common(monkeypatch, [self._make_status("v1col")])
        monkeypatch.setattr(
            "indexed.core.versioning.detect_engine_version", lambda path: "1"
        )

        def fake_svc_search(query, **kwargs):
            return {"v1col": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        set_simple_output(True)
        try:
            result = runner.invoke(search_cmd.app, ["my-query", "--rerank"])

            assert result.exit_code == 0
            # stdout: still pure JSON, with no notice text in it.
            json.loads(result.stdout)
            assert "no effect" not in result.stdout
            # stderr: carries the notice, as one plain line (no Rich panel
            # borders — the shared `console` is bound to stdout).
            assert "no effect" in result.stderr
            assert "v2-only" in result.stderr
            assert "╭" not in result.stderr
        finally:
            reset_simple_output()

    def test_rerank_on_mixed_v1_v2_search_prints_no_hint(self, monkeypatch):
        """--rerank on a search spanning one v1 and one v2 collection prints
        no hint — the flag DID apply, to the v2 collection."""
        self._wire_common(
            monkeypatch, [self._make_status("v1col"), self._make_status("v2col")]
        )

        def fake_detect(path):
            return "2" if path.name == "v2col" else "1"

        monkeypatch.setattr(
            "indexed.core.versioning.detect_engine_version", fake_detect
        )

        def fake_svc_search(query, **kwargs):
            return {"v1col": {"results": []}, "v2col": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query", "--rerank"])

        assert result.exit_code == 0
        assert "no effect" not in result.stdout

    def test_rerank_none_default_prints_no_hint_even_if_v1_only(self, monkeypatch):
        """Flag omitted (rerank stays None) → no hint at all, even against
        an all-v1 fleet — the hint is only for an explicit, defeated --rerank."""
        self._wire_common(monkeypatch, [self._make_status("v1col")])
        detect_calls = []
        monkeypatch.setattr(
            "indexed.core.versioning.detect_engine_version",
            lambda path: detect_calls.append(path) or "1",
        )

        def fake_svc_search(query, **kwargs):
            return {"v1col": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query"])

        assert result.exit_code == 0
        assert "no effect" not in result.stdout
        # detect_engine_version is only invoked when rerank is True.
        assert detect_calls == []


class TestGitFlags:
    """Tests for --changed-since / --git-provenance on `index search` (#60/#146)."""

    def _make_status(self, name: str):
        from unittest.mock import Mock

        s = Mock()
        s.name = name
        s.indexers = ["default"]
        return s

    def _wire_common(self, monkeypatch, statuses):
        from unittest.mock import Mock, MagicMock

        monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
        monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: Mock())
        # No on-disk manifest for the mocked collection → no repo to validate
        # the ref against; the bad-ref case wires its own base path.
        monkeypatch.setattr(search_cmd, "_files_base_path", lambda *a, **kw: None)

        phased_mock = MagicMock()
        phased_mock.__enter__ = Mock(return_value=phased_mock)
        phased_mock.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(
            search_cmd, "create_phased_progress", lambda **kw: phased_mock
        )

    def test_search_help_shows_both_git_flags(self):
        result = runner.invoke(search_cmd.app, ["--help"])

        assert result.exit_code == 0
        clean = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
        assert "--changed-since" in clean
        assert "--git-provenance" in clean
        assert "--no-git-provenance" in clean
        assert "--git-line-blame" in clean
        assert "--no-git-line-blame" in clean
        assert "--git-rerank" in clean
        assert "--no-git-rerank" in clean
        assert "--freshness" in clean

    def test_rerank_flag_and_config_default_reach_svc_search(self, monkeypatch):
        """Omitted → ``core.v1.search.git_rerank``; explicit --no-* wins (#144)."""
        from indexed.core.v1.config_models import CoreV1SearchConfig

        self._wire_common(monkeypatch, [self._make_status("col1")])
        captured: List[Dict[str, Any]] = []

        def fake_svc_search(query, **kwargs):
            captured.append(kwargs)
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)
        monkeypatch.setattr(
            search_cmd,
            "_load_search_config",
            lambda: CoreV1SearchConfig(git_rerank=True),
        )

        assert runner.invoke(search_cmd.app, ["my-query"]).exit_code == 0
        assert captured[-1]["git_rerank"] is True

        assert (
            runner.invoke(search_cmd.app, ["my-query", "--no-git-rerank"]).exit_code
            == 0
        )
        assert captured[-1]["git_rerank"] is False

    def test_flags_reach_svc_search(self, monkeypatch):
        self._wire_common(monkeypatch, [self._make_status("col1")])
        captured: Dict[str, Any] = {}

        def fake_svc_search(query, **kwargs):
            captured.update(kwargs)
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(
            search_cmd.app,
            [
                "my-query",
                "--changed-since",
                "HEAD~1",
                "--git-provenance",
                "--git-line-blame",
            ],
        )

        assert result.exit_code == 0
        assert captured["changed_since"] == "HEAD~1"
        assert captured["git_provenance"] is True
        assert captured["git_line_blame"] is True

    def test_freshness_flag_reaches_svc_search(self, monkeypatch):
        """#146 slice 1: the advisory is opt-in, and only then asked for."""
        self._wire_common(monkeypatch, [self._make_status("col1")])
        captured: Dict[str, Any] = {}

        def fake_svc_search(query, **kwargs):
            captured.update(kwargs)
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query", "--freshness"])

        assert result.exit_code == 0
        assert captured["include_freshness"] is True

    def test_omitted_flags_forward_nothing(self, monkeypatch):
        """Neither flag given → no git kwarg at all, exactly as before."""
        self._wire_common(monkeypatch, [self._make_status("col1")])
        captured: Dict[str, Any] = {}

        def fake_svc_search(query, **kwargs):
            captured.update(kwargs)
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query"])

        assert result.exit_code == 0
        assert "changed_since" not in captured
        assert "git_provenance" not in captured
        assert "git_line_blame" not in captured
        assert "include_freshness" not in captured

    def test_invalid_ref_exits_nonzero(self, monkeypatch, git_repo):
        """A typo'd ref must fail loud, not come back unfiltered."""
        self._wire_common(monkeypatch, [self._make_status("col1")])
        monkeypatch.setattr(search_cmd, "_engine_of", lambda *a, **kw: "2")
        monkeypatch.setattr(
            search_cmd, "_files_base_path", lambda *a, **kw: str(git_repo)
        )
        monkeypatch.setattr(
            search_cmd, "svc_search", lambda query, **kw: {"col1": {"results": []}}
        )

        result = runner.invoke(search_cmd.app, ["my-query", "--changed-since", "nope"])

        assert result.exit_code == 1
        assert "not a valid git ref" in result.stdout

    @pytest.mark.parametrize(
        "ref",
        [
            "--upload-pack=touch /tmp/x",
            "; rm -rf /tmp/x",
            "--output=/tmp/x",
            "a" * 500,
        ],
    )
    def test_hostile_ref_exits_one_with_the_json_error(
        self, monkeypatch, git_repo, ref
    ):
        """An option-shaped or metacharacter ref is a bad request, not a search.

        Pairs with ``test_changed_paths_rejects_option_shaped_and_metacharacter_refs``
        so a later ``shell=True`` / dropped ``--`` refactor is caught on both
        surfaces (#279 review, finding 3).
        """
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        self._wire_common(monkeypatch, [self._make_status("col1")])
        monkeypatch.setattr(search_cmd, "_engine_of", lambda *a, **kw: "2")
        monkeypatch.setattr(
            search_cmd, "_files_base_path", lambda *a, **kw: str(git_repo)
        )
        monkeypatch.setattr(
            search_cmd, "svc_search", lambda query, **kw: {"col1": {"results": []}}
        )

        set_simple_output(True)
        try:
            result = runner.invoke(search_cmd.app, ["my-query", "--changed-since", ref])
        finally:
            reset_simple_output()

        assert result.exit_code == 1
        assert "not a valid git ref" in json.loads(result.stdout)["error"]

    def test_non_git_collection_exits_nonzero(self, monkeypatch, tmp_path):
        """A NAMED files collection with no repo behind it cannot be filtered:
        the old validator skipped it and returned unfiltered rows at exit 0."""
        from unittest.mock import patch

        self._wire_common(monkeypatch, [self._make_status("col1")])
        monkeypatch.setattr(search_cmd, "_engine_of", lambda *a, **kw: "2")
        outside = tmp_path / "not-a-repo"
        outside.mkdir()
        monkeypatch.setattr(
            search_cmd, "_files_base_path", lambda *a, **kw: str(outside)
        )
        searched: List[Any] = []

        def fake_svc_search(query, **kwargs):
            searched.append(kwargs)
            return {"col1": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        with patch.object(search_cmd, "print_error") as mock_error:
            result = runner.invoke(
                search_cmd.app,
                ["my-query", "--collection", "col1", "--changed-since", "HEAD"],
            )

        assert result.exit_code == 1
        message = mock_error.call_args[0][0]
        assert "cannot be applied" in message
        assert "not inside a git repository" in message
        assert searched == []

    def test_named_v1_collection_exits_nonzero(self, monkeypatch, git_repo):
        """v1 ignores the filter (documented) — naming such a collection and
        asking for a filtered search is a failed request, not a quiet degrade."""
        from unittest.mock import patch

        self._wire_common(monkeypatch, [self._make_status("col1")])
        monkeypatch.setattr(
            search_cmd, "_files_base_path", lambda *a, **kw: str(git_repo)
        )
        monkeypatch.setattr(search_cmd, "_engine_of", lambda *a, **kw: "1")

        with patch.object(search_cmd, "print_error") as mock_error:
            result = runner.invoke(
                search_cmd.app,
                ["my-query", "--collection", "col1", "--changed-since", "HEAD"],
            )

        assert result.exit_code == 1
        assert "v1 engine" in mock_error.call_args[0][0]

    def test_search_all_collections_warns_instead_of_vetoing(
        self, monkeypatch, tmp_path
    ):
        """Searching EVERY collection stays allowed when one of them cannot
        carry the filter — the renderers announce it per collection instead."""
        self._wire_common(
            monkeypatch, [self._make_status("nogit"), self._make_status("col2")]
        )
        outside = tmp_path / "not-a-repo"
        outside.mkdir()

        def base_path(_collections, name):
            return str(outside) if name == "nogit" else None

        monkeypatch.setattr(search_cmd, "_files_base_path", base_path)
        searched: List[Any] = []

        def fake_svc_search(query, **kwargs):
            searched.append(kwargs)
            return {"col2": {"results": []}}

        monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)

        result = runner.invoke(search_cmd.app, ["my-query", "--changed-since", "HEAD"])

        assert result.exit_code == 0, result.stdout
        assert searched and searched[0]["changed_since"] == "HEAD"

    def test_all_collections_ignores_v1_ref_absence(self, monkeypatch, git_repo):
        from tests.conftest import run_git

        v2 = git_repo / "v2repo"
        v2.mkdir()
        run_git(v2, "init")
        (v2 / "file.txt").write_text("file")
        run_git(v2, "add", ".")
        run_git(v2, "commit", "-m", "v2")
        run_git(v2, "branch", "v2-only")
        self._wire_common(
            monkeypatch, [self._make_status("v1"), self._make_status("v2")]
        )
        monkeypatch.setattr(
            search_cmd,
            "_files_base_path",
            lambda _, name: str(git_repo if name == "v1" else v2),
        )
        monkeypatch.setattr(
            search_cmd, "_engine_of", lambda _, name: "1" if name == "v1" else "2"
        )
        searched = []
        monkeypatch.setattr(
            search_cmd,
            "svc_search",
            lambda query, **kwargs: searched.append(kwargs) or {"v2": {"results": []}},
        )
        result = runner.invoke(
            search_cmd.app, ["my-query", "--changed-since", "v2-only"]
        )
        assert result.exit_code == 0, result.stdout
        assert searched[0]["changed_since"] == "v2-only"


class TestGitFilterSkipRendering:
    """A skipped ``--changed-since`` filter must be announced, never silent."""

    def test_skipped_filter_warns_with_collection_and_ref(self, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setattr(search_render, "console", Console(width=120))
        results: Dict[str, Any] = {
            "nogit": {
                "results": [
                    {
                        "id": "doc1",
                        "path": "/path/doc1",
                        "matchedChunks": [
                            {"id": "c1", "score": 0.4, "content": {"indexedData": "x"}}
                        ],
                    }
                ],
                "gitFilter": {
                    "ref": "HEAD~1",
                    "applied": False,
                    "reason": "unknown-ref",
                },
            }
        }

        with patch.object(search_render, "print_warning") as mock_warn:
            search_render.format_search_results_compact("query", results=results)

        messages = [call[0][0] for call in mock_warn.call_args_list]
        assert any(
            "nogit" in m and "HEAD~1" in m and "unfiltered" in m for m in messages
        )

    def test_applied_filter_prints_no_skip_warning(self, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setattr(search_render, "console", Console(width=120))
        results: Dict[str, Any] = {
            "c1": {
                "results": [
                    {
                        "id": "doc1",
                        "path": "/path/doc1",
                        "matchedChunks": [
                            {"id": "c1", "score": 0.4, "content": {"indexedData": "x"}}
                        ],
                    }
                ],
                "gitFilter": {"ref": "HEAD~1", "applied": True},
            }
        }

        with patch.object(search_render, "print_warning") as mock_warn:
            search_render.format_search_results_compact("query", results=results)

        assert mock_warn.call_count == 0


class TestGitAnnotationSkipRendering:
    """A skipped ``--git-provenance``/``--git-line-blame`` must be announced too.

    Both are v2-only (README:441-442); on a v1 collection the rows arrive with
    no attribution at all, and before this the CLI printed nothing (dogfood M7).
    """

    @pytest.mark.parametrize(
        ("status_key", "expected"),
        [
            ("gitProvenance", "commit attribution"),
            ("gitLineBlame", "per-line attribution"),
        ],
    )
    def test_skipped_annotation_warns_with_collection(
        self, monkeypatch, status_key, expected
    ):
        from unittest.mock import patch

        monkeypatch.setattr(search_render, "console", Console(width=120))
        results: Dict[str, Any] = {
            "v1demo": {
                "results": [
                    {
                        "id": "doc1",
                        "path": "/path/doc1",
                        "matchedChunks": [
                            {"id": "c1", "score": 0.4, "content": {"indexedData": "x"}}
                        ],
                    }
                ],
                status_key: {"applied": False, "reason": "v1-engine"},
            }
        }

        with patch.object(search_render, "print_warning") as mock_warn:
            search_render.format_search_results_compact("query", results=results)

        messages = [call[0][0] for call in mock_warn.call_args_list]
        assert any(
            "v1demo" in m and "not applied" in m and expected in m for m in messages
        ), messages

    def test_applied_annotation_prints_no_skip_warning(self, monkeypatch):
        from unittest.mock import patch

        monkeypatch.setattr(search_render, "console", Console(width=120))
        results: Dict[str, Any] = {
            "c1": {
                "results": [
                    {
                        "id": "doc1",
                        "path": "/path/doc1",
                        "matchedChunks": [
                            {"id": "c1", "score": 0.4, "content": {"indexedData": "x"}}
                        ],
                    }
                ],
                "gitProvenance": {"applied": True},
            }
        }

        with patch.object(search_render, "print_warning") as mock_warn:
            search_render.format_search_results_compact("query", results=results)

        assert mock_warn.call_count == 0


class TestFormatSearchResultsCompactEdgeCases:
    """Tests for edge cases in compact formatter."""

    def test_compact_skips_error_collections(self, monkeypatch):
        """format_search_results_compact excludes error collections from the
        results listing, but must still surface the failure (foundation/6
        E10, CLI twin of the MCP formatting bug)."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        with patch.object(search_render, "print_error") as mock_error:
            results: Dict[str, Any] = {
                "error-coll": {"error": "unavailable"},
                "good-coll": {"results": [{"id": "doc1", "score": 0.5}]},
            }
            search_render.format_search_results_compact("query", results=results)

        joined = "\n".join(outputs)
        assert "error-coll" not in joined
        assert "good-coll" in joined

        mock_error.assert_called_once()
        error_message = mock_error.call_args[0][0]
        assert "error-coll" in error_message
        assert "unavailable" in error_message

    def test_compact_skips_empty_collections(self, monkeypatch, capsys):
        """format_search_results_compact should skip collections with no results."""
        outputs: List[str] = []

        def fake_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            outputs.append(text)

        monkeypatch.setattr(search_render, "console", Console(width=120))
        monkeypatch.setattr(search_render.console, "print", fake_print)

        results: Dict[str, Any] = {
            "empty-coll": {"results": []},
        }
        search_render.format_search_results_compact("query", results=results)

        joined = "\n".join(outputs)
        assert "empty-coll" not in joined
        assert "No results found" in capsys.readouterr().out


def test_v1_invalid_ref_is_shape_problem_not_ref_problem(monkeypatch, git_repo):
    monkeypatch.setattr(search_cmd, "_files_base_path", lambda *a: str(git_repo))
    monkeypatch.setattr(search_cmd, "_engine_of", lambda *a: "1")
    problems = search_cmd._changed_since_problems("missing-ref", "unused", ["v1"])
    assert len(problems) == 1
    assert problems[0][0] == search_cmd._SHAPE_PROBLEM
    assert "v1 engine" in problems[0][1]
    monkeypatch.setattr(search_cmd, "_engine_of", lambda *a: "2")
    assert (
        search_cmd._changed_since_problems("missing-ref", "unused", ["v2"])[0][0]
        == search_cmd._REF_PROBLEM
    )


class TestWorkspaceSelectionScope:
    """#344: a committed ``indexed.toml`` narrows the default search scope."""

    def _status(self, name: str):
        from unittest.mock import Mock

        status = Mock()
        status.name = name
        status.indexers = ["default"]
        return status

    def _selection(self, names):
        from indexed.config.workspace_selection import (
            SelectedCollection,
            WorkspaceSelection,
        )

        return WorkspaceSelection(
            path=Path("/repo/indexed.toml"),
            root=Path("/repo"),
            collections=tuple(SelectedCollection(name=name) for name in names),
        )

    def _install(self, monkeypatch, selection, statuses, seen, *, warnings=()):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, Mock

        context = type(
            "SelectionContext",
            (),
            {
                "collections_path": Path("/tmp/test-collections"),
                "mode": "global",
                "config_service": MagicMock(),
                "workspace": Path("/repo"),
                "selection": selection,
                "warnings": tuple(warnings),
            },
        )()
        monkeypatch.setattr(
            "indexed.cli.composition.resolve_collections_context",
            lambda *args, **kwargs: context,
        )

        def fake_status(names=None, *args, **kwargs):
            if names is None:
                return statuses
            return [status for status in statuses if status.name in names]

        monkeypatch.setattr(search_cmd, "status", fake_status)
        monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kwargs: None)
        monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
        # A SourceConfig stand-in that keeps the name: the config list is how a
        # collection reaches svc_search.
        monkeypatch.setattr(
            search_cmd, "SourceConfig", lambda **kwargs: SimpleNamespace(**kwargs)
        )

        def fake_search(query, configs, *args, **kwargs):
            seen.extend(config.name for config in configs)
            return {config.name: {"results": []} for config in configs}

        monkeypatch.setattr(search_cmd, "svc_search", fake_search)
        phased = MagicMock()
        phased.__enter__ = Mock(return_value=phased)
        phased.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(
            search_cmd, "create_phased_progress", lambda **kwargs: phased
        )
        return context

    def test_search_without_collection_searches_only_the_selection(
        self, monkeypatch
    ) -> None:
        """R1/R2: the store is enumerated, then narrowed to the definition."""
        seen: list = []
        self._install(
            monkeypatch,
            self._selection(("docs",)),
            [self._status("notes"), self._status("docs")],
            seen,
        )

        result = runner.invoke(search_cmd.app, ["my-query"])

        assert result.exit_code == 0, result.stdout
        assert seen == ["docs"]

    def test_no_selection_searches_every_collection(self, monkeypatch) -> None:
        """R4: a workspace without a definition loses nothing."""
        seen: list = []
        self._install(
            monkeypatch,
            None,
            [self._status("notes"), self._status("docs")],
            seen,
        )

        result = runner.invoke(search_cmd.app, ["my-query"])

        assert result.exit_code == 0, result.stdout
        assert seen == ["notes", "docs"]

    def test_out_of_selection_collection_warns_and_runs(self, monkeypatch) -> None:
        """R5: the definition is a default scope, not an access boundary."""
        seen: list = []
        self._install(
            monkeypatch,
            self._selection(("docs",)),
            [self._status("docs"), self._status("notes")],
            seen,
        )

        result = runner.invoke(search_cmd.app, ["my-query", "--collection", "notes"])

        assert result.exit_code == 0, result.stdout
        assert seen == ["notes"]
        assert "outside the workspace selection" in result.stdout

    def test_out_of_selection_warning_stays_off_json_stdout(self, monkeypatch) -> None:
        """Machine mode keeps stdout parseable: the notice goes to stderr."""
        import json

        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        seen: list = []
        self._install(
            monkeypatch,
            self._selection(("docs",)),
            [self._status("docs"), self._status("notes")],
            seen,
        )

        set_simple_output(True)
        try:
            result = runner.invoke(
                search_cmd.app, ["my-query", "--collection", "notes"]
            )
        finally:
            reset_simple_output()

        assert result.exit_code == 0
        assert "outside the workspace selection" in result.stderr
        assert "documents" in json.loads(result.stdout)

    def test_a_selected_collection_that_vanished_is_named_and_the_rest_search(
        self, monkeypatch
    ) -> None:
        """R4: a dead source is named per source, never a silent narrowing.

        Before #340 this exited 1 with no payload at all, so one deleted
        collection blanked a query the other two could answer.
        """
        from indexed.config.workspace_selection import UnresolvedEntry

        seen: list = []
        selection = self._selection(("docs",))
        selection = type(selection)(
            path=selection.path,
            root=selection.root,
            collections=selection.collections,
            unresolved=(
                UnresolvedEntry(
                    entry="gone",
                    name="gone",
                    reason=(
                        "Workspace definition '/repo/indexed.toml' selects "
                        "collection 'gone', which is not in the store."
                    ),
                    position=1,
                ),
            ),
        )
        self._install(monkeypatch, selection, [self._status("docs")], seen)

        result = runner.invoke(search_cmd.app, ["my-query", "--json"])

        assert result.exit_code == 0, result.stdout
        payload = json.loads(result.stdout)
        assert seen == ["docs"]
        assert payload["collections"] == ["docs"]
        assert [source["collection"] for source in payload["sources"]] == [
            "docs",
            "gone",
        ]
        assert payload["sources"][1]["status"] == "missing"
        assert "is not in the store" in payload["sources"][1]["error"]
        assert payload["collection_errors"] == [
            {"collection": "gone", "error": payload["sources"][1]["error"]}
        ]
        assert "not in the store" in result.stderr

    def test_a_dead_selection_still_states_the_floor(self, monkeypatch) -> None:
        """No search ran, but the payload still states the floor it would use.

        MCP's twin branch reports the effective floor on the same
        all-sources-unusable payload (``mcp/tools.py::search_workspace``), so a
        client must read the same `min_relevance`/`abstained` pair whichever
        surface answered — otherwise the CLI's dead scope looks like a build
        with no floor at all.
        """
        from indexed.config.workspace_selection import UnresolvedEntry

        seen: list = []
        selection = self._selection(())
        selection = type(selection)(
            path=selection.path,
            root=selection.root,
            collections=(),
            unresolved=(
                UnresolvedEntry(
                    entry="gone",
                    name="gone",
                    reason=(
                        "Workspace definition '/repo/indexed.toml' selects "
                        "collection 'gone', which is not in the store."
                    ),
                    position=0,
                ),
            ),
        )
        self._install(monkeypatch, selection, [], seen)

        result = runner.invoke(search_cmd.app, ["my-query", "--json"])

        assert result.exit_code == 0, result.stdout
        payload = json.loads(result.stdout)
        assert seen == []
        assert payload["documents"] == []
        assert [source["status"] for source in payload["sources"]] == ["missing"]
        # The effective floor, not a literal: no search ran, so the scope states
        # the configured default it would have applied.
        assert payload["min_relevance"] == CoreV1SearchConfig().min_relevance
        assert payload["abstained"] is False


def test_search_help_states_what_limit_counts_in_each_view():
    """`--limit` is per collection in the list views and a total in the passage view.

    The option help used to say only "Number of results per collection", which the
    default view does not honour: `--limit 3` on a three-collection scope printed
    `3 of 12 hits`, three rows where the help promised nine. The behaviour is
    deliberate (pinned by the `N of M hits` heading test); the description was the
    lie, and this is the test that keeps it from drifting back.
    """
    runner = CliRunner()
    result = runner.invoke(search_cmd.app, ["--help"])

    assert result.exit_code == 0
    clean = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
    # The option table wraps help text inside a bordered column, so the sentence
    # only reads whole once the box glyphs are gone and the whitespace collapses.
    prose = " ".join(re.sub(r"[│╭╮╰╯─]", " ", clean).split())
    assert "per collection in --compact and --no-content" in prose
    assert "in total in the passage view" in prose


def _capped_scope_with_a_weak_document() -> Dict[str, Any]:
    """Three collections at `--limit 2`, each one weak document behind the cap.

    Every collection returned two documents — the cap — and in every collection
    the second scores `0.1`, so `apply_relevance_floor` deletes it before the
    renderer runs. The fetch was capped at two per collection; what the renderer
    sees holds three documents, one per collection, so nothing the payload still
    carries sits on the cap.
    """

    def doc(name: str, collection: str, score: float) -> Dict[str, Any]:
        return {
            "id": f"{collection}/{name}.md",
            "path": f"/corpus/{collection}/{name}.md",
            "matchedChunks": [
                {
                    "chunkNumber": 1,
                    "score": score,
                    "content": {"indexedData": f"passage {name} from {collection}"},
                }
            ],
        }

    return {
        "wiki": {
            "scoreKind": "cosine",
            "results": [doc("a", "wiki", 0.9), doc("b", "wiki", 0.1)],
        },
        "issues": {
            "scoreKind": "cosine",
            "results": [doc("a", "issues", 0.9), doc("b", "issues", 0.1)],
        },
        "code": {
            "scoreKind": "cosine",
            "results": [doc("a", "code", 0.9), doc("b", "code", 0.1)],
        },
    }


def test_search_heading_names_the_cap_even_when_the_floor_trims_a_document(
    monkeypatch,
):
    """The cap note is a fact about the fetch, so the floor cannot swallow it (#470).

    `search.py` applied `apply_relevance_floor` before rendering, so the shipped
    `_quota_detail` judged the cap on the trimmed payload: with `--limit 2`,
    `--compact` and a floor that removes the fetched tail, every collection fell
    below its quota and the heading read `3 documents across 3 collections` with
    no note while the same fetch had been capped at two per collection — the
    number that names a cap-dependent count reads as the total again, which is
    the defect #470 exists to prevent.
    """
    from unittest.mock import MagicMock, Mock

    statuses = [
        type("S", (), {"name": name, "indexers": ["default"], "source_type": "files"})()
        for name in ("wiki", "issues", "code")
    ]

    monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
    monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
    monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
    monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: Mock())
    monkeypatch.setattr(
        search_cmd,
        "svc_search",
        lambda *a, **kw: _capped_scope_with_a_weak_document(),
    )

    phased_mock = MagicMock()
    phased_mock.__enter__ = Mock(return_value=phased_mock)
    phased_mock.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(search_cmd, "create_phased_progress", lambda **kw: phased_mock)

    result = runner.invoke(
        search_cmd.app,
        ["my-query", "--compact", "--limit", "2", "--min-relevance", "0.45"],
    )

    assert result.exit_code == 0, result.stdout
    heading = result.stdout.splitlines()[0]
    # The floor removed a fetched document from every collection, so three is
    # what the page holds...
    assert "3 documents across 3 collections" in heading, heading
    # ...and the fetch was still capped at two per collection.
    assert "top 2 per collection, more may match" in heading, heading
