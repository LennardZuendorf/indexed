"""Unit tests for ``mcp.formatting.build_search_payload`` — the one machine shape.

The payload is documented in ``docs/spec/tech/app/app-search-result-contract.md`` and typed in
``indexed.protocols.results`` (issues #108/#109). These tests pin the three
properties the shape exists for:

- documents state their own facts once (collection/source/id/url/score_kind),
  hits carry only relevance/score/locator/text;
- ranking is one comparable measure across v1 (squared-L2, lower better) and
  v2 (cosine/rerank, higher better);
- the locator is HONEST: a line span where lines exist, a page where pages
  exist, a heading path where only headings exist, and ``document`` where
  nothing is known — never an invented range.
"""

from __future__ import annotations

import pytest

from indexed.mcp.formatting import V1_SCORE_KIND, build_locator, build_search_payload


pytestmark = pytest.mark.unit


def _doc(doc_id: str, score: float, **chunk) -> dict:
    """A matched document with one chunk; ``chunk`` overrides its content."""
    content = {"indexedData": f"text for {doc_id}"}
    content.update(chunk.pop("content", {}))
    return {
        "id": doc_id,
        "url": f"u/{doc_id}",
        "matchedChunks": [{"chunkNumber": 0, "score": score, "content": content}],
        **chunk,
    }


def _ids(payload: dict) -> list[str]:
    return [hit["text"] for doc in payload["documents"] for hit in doc["hits"]]


# --- ranking -----------------------------------------------------------------


def test_v1_lower_squared_l2_ranks_first() -> None:
    """v1 carries no ``scoreKind``: squared-L2 distance, lower is better."""
    raw = {"v1-coll": {"results": [_doc("worst", 3.0), _doc("best", 0.1)]}}
    payload = build_search_payload(raw, "q")

    assert _ids(payload) == ["text for best", "text for worst"]
    assert payload["documents"][0]["score_kind"] == V1_SCORE_KIND
    assert payload["documents"][0]["hits"][0]["score"] == 0.1


def test_v2_cosine_higher_ranks_first() -> None:
    raw = {
        "v2-coll": {
            "scoreKind": "cosine",
            "results": [_doc("worst", 0.02), _doc("best", 0.9)],
        }
    }
    payload = build_search_payload(raw, "q")

    assert _ids(payload) == ["text for best", "text for worst"]
    assert payload["documents"][0]["score_kind"] == "cosine"


def test_near_ties_rank_before_output_rounding() -> None:
    raw = {
        "a": {"scoreKind": "cosine", "results": [_doc("worse", 0.50001)]},
        "b": {"scoreKind": "cosine", "results": [_doc("better", 0.50004)]},
    }
    payload = build_search_payload(raw, "q")

    assert [doc["id"] for doc in payload["documents"]] == ["better", "worse"]
    assert [doc["hits"][0]["relevance"] for doc in payload["documents"]] == [0.5, 0.5]


def test_mixed_engines_rank_on_one_comparable_relevance() -> None:
    """A better v2 hit outranks a worse v1 hit and vice-versa — the ranking is
    not "v2 always first". l2 d²=0.1 -> rel 0.95; cosine 0.9 -> 0.9."""
    raw = {
        "v1-coll": {"results": [_doc("v1-strong", 0.1), _doc("v1-weak", 1.6)]},
        "v2-coll": {
            "scoreKind": "cosine",
            "results": [_doc("v2-strong", 0.9), _doc("v2-weak", 0.4)],
        },
    }
    payload = build_search_payload(raw, "q")

    assert _ids(payload) == [
        "text for v1-strong",
        "text for v2-strong",
        "text for v2-weak",
        "text for v1-weak",
    ]
    relevance = [
        hit["relevance"] for doc in payload["documents"] for hit in doc["hits"]
    ]
    assert relevance == [0.95, 0.9, 0.4, 0.2]


def test_reranked_collection_reports_real_score_kind_not_cosine() -> None:
    """issue #186: a consumer must see ``rerank``, not the higher-is-better
    bool collapsed into ``cosine``."""
    raw = {"v2-coll": {"scoreKind": "rerank", "results": [_doc("d1", 6.27)]}}
    payload = build_search_payload(raw, "q")

    assert payload["documents"][0]["score_kind"] == "rerank"
    assert payload["documents"][0]["hits"][0]["score"] == 6.27


def test_rerank_logit_lands_inside_the_unit_interval() -> None:
    """An unbounded rerank logit must not sit outside the [0,1] range a cosine
    relevance occupies when the two are ranked together (issue #186)."""
    raw = {
        "v2-cosine": {"scoreKind": "cosine", "results": [_doc("cos", 0.9)]},
        "v2-rerank": {"scoreKind": "rerank", "results": [_doc("rr", 6.27)]},
    }
    payload = build_search_payload(raw, "q")
    relevance = {
        hit["text"]: hit["relevance"] for d in payload["documents"] for hit in d["hits"]
    }

    assert 0.0 < relevance["text for rr"] < 1.0
    assert relevance["text for cos"] == 0.9


# --- grouping: document facts stated once ------------------------------------


def test_document_level_facts_are_stated_once_not_per_hit() -> None:
    """The old flat payload repeated collection/document_id/document_url on
    every chunk; the grouped payload states them once per document."""
    raw = {
        "coll": {
            "sourceType": "localFiles",
            "results": [
                {
                    "id": "d1",
                    "url": "file:///d1.py",
                    "matchedChunks": [
                        {
                            "chunkNumber": i,
                            "score": 0.1 * i,
                            "content": {"indexedData": f"c{i}"},
                        }
                        for i in (1, 2, 3)
                    ],
                }
            ],
        }
    }
    payload = build_search_payload(raw, "q")

    assert payload["counts"] == {"documents": 1, "hits": 3}
    doc = payload["documents"][0]
    assert doc["collection"] == "coll"
    assert doc["id"] == "d1"
    assert doc["source_type"] == "localFiles"
    for hit in doc["hits"]:
        # Document-level facts stay on the document; a hit carries only its own
        # score, locator and text, plus the optional chunk handle (#219).
        assert {"relevance", "score", "locator", "text"} <= set(hit)
        assert set(hit) <= {"relevance", "score", "locator", "text", "chunk", "ref"}


def test_documents_are_ordered_by_their_best_hit() -> None:
    raw = {
        "coll": {
            "results": [
                {
                    "id": "worse",
                    "url": "u/w",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 1.0,
                            "content": {"indexedData": "w"},
                        }
                    ],
                },
                {
                    "id": "better",
                    "url": "u/b",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.2,
                            "content": {"indexedData": "b"},
                        }
                    ],
                },
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    assert [d["id"] for d in payload["documents"]] == ["better", "worse"]


def test_document_without_url_or_source_type_omits_them() -> None:
    """Absent facts are omitted, not emitted as null/empty strings."""
    raw = {
        "coll": {
            "results": [
                {
                    "id": "d1",
                    "url": "",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.5,
                            "content": {"indexedData": "x"},
                        }
                    ],
                }
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    doc = payload["documents"][0]
    assert "url" not in doc
    assert "source_type" not in doc


def test_path_is_stated_once_on_the_document_not_per_hit() -> None:
    """A path on every hit is the boilerplate this shape removes: the document
    carries it, the hits carry only the range."""
    raw = {
        "coll": {
            "results": [
                {
                    "id": "a.py",
                    "url": "file:///repo/src/a.py",
                    "matchedChunks": [
                        {
                            "chunkNumber": i,
                            "score": 0.1 * i,
                            "content": {
                                "indexedData": f"chunk {i}",
                                "metadata": {
                                    "start_line": i,
                                    "end_line": i,
                                    "file_path": "/repo/src/a.py",
                                },
                            },
                        }
                        for i in (1, 2, 3)
                    ],
                }
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    doc = payload["documents"][0]
    assert doc["path"] == "/repo/src/a.py"
    for hit in doc["hits"]:
        assert "path" not in hit["locator"]
        assert hit["locator"]["kind"] == "line_span"


def test_file_url_that_restates_the_path_is_dropped() -> None:
    """``url: file://<path>`` adds nothing the document already says."""
    raw = {
        "coll": {
            "results": [
                {
                    "id": "a.py",
                    "url": "file:///repo/a.py",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.5,
                            "content": {
                                "indexedData": "x",
                                "metadata": {
                                    "start_line": 0,
                                    "end_line": 1,
                                    "file_path": "/repo/a.py",
                                },
                            },
                        }
                    ],
                }
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    doc = payload["documents"][0]
    assert doc["path"] == "/repo/a.py"
    assert "url" not in doc


def test_url_that_adds_information_is_kept() -> None:
    """A Jira/Outline url says where to open the document — never dropped."""
    raw = {
        "coll": {
            "results": [
                {
                    "id": "T-1",
                    "url": "https://jira.example/browse/T-1",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.5,
                            "content": {
                                "indexedData": "x",
                                "metadata": {"headings": ["Summary"]},
                            },
                        }
                    ],
                }
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    assert payload["documents"][0]["url"] == "https://jira.example/browse/T-1"


# --- locator honesty ---------------------------------------------------------


def test_code_chunk_gets_a_one_based_line_span() -> None:
    """Code metadata is 0-based inclusive on disk; the locator is 1-based
    inclusive, matching what `grep -n` and every editor show."""
    locator = build_locator(
        {"start_line": 20, "end_line": 38, "file_path": "src/a.py"}, "file:///x/a.py"
    )

    assert locator == {
        "kind": "line_span",
        "path": "src/a.py",
        "start_line": 21,
        "end_line": 39,
    }


def test_line_span_falls_back_to_a_file_url_path() -> None:
    locator = build_locator({"start_line": 0, "end_line": 0}, "file:///repo/src/a.py")

    assert locator == {
        "kind": "line_span",
        "path": "/repo/src/a.py",
        "start_line": 1,
        "end_line": 1,
    }


def test_paginated_document_gets_a_page_locator() -> None:
    locator = build_locator({"page": 7, "headings": ["Intro"]}, "https://x/doc.pdf")

    assert locator == {"kind": "page", "page": 7}


def test_prose_document_gets_a_heading_path() -> None:
    locator = build_locator(
        {"headings": ["Search", "Output shape"]}, "file:///docs/search.md"
    )

    assert locator == {
        "kind": "headings",
        "headings": ["Search", "Output shape"],
        "path": "/docs/search.md",
    }


def test_empty_heading_path_is_document_not_an_empty_headings_locator() -> None:
    """Prose converters emit ``headings: [""]`` for whole-file chunks. A
    ``headings`` locator with no headings would claim a precision the chunk does
    not have, so it must fall through to ``document``; genuine headings survive
    the cleaning, and blank ones are dropped rather than kept."""
    assert build_locator({"headings": [""]}, "file:///docs/a.md") == {
        "kind": "document",
        "path": "/docs/a.md",
    }
    assert build_locator({"headings": ["", "   "]}, "") == {"kind": "document"}
    assert build_locator({"headings": ["", " Real "]}, "") == {
        "kind": "headings",
        "headings": ["Real"],
    }
    # Non-strings are dropped, not stringified: ``{"headings": [None]}`` must not
    # become a locator claiming the chunk sits under a heading called "None".
    assert build_locator({"headings": [None]}, "") == {"kind": "document"}
    assert build_locator({"headings": [0, " Real "]}, "") == {
        "kind": "headings",
        "headings": ["Real"],
    }


def test_chunk_without_any_position_says_document_not_a_fake_range() -> None:
    """The honesty constraint: Markdown/Jira/Confluence chunks that carry no
    line span and no headings must NOT invent a range."""
    assert build_locator({}, "https://jira.example/T-1") == {"kind": "document"}
    assert build_locator(None, "") == {"kind": "document"}
    # A partial pair (start without end) is not a range either.
    assert build_locator({"start_line": 4}, "file:///a.py") == {
        "kind": "document",
        "path": "/a.py",
    }


def test_line_span_outranks_a_page_which_outranks_headings() -> None:
    both = {
        "start_line": 3,
        "end_line": 4,
        "file_path": "a.py",
        "page": 2,
        "headings": ["h"],
    }
    assert build_locator(both, "")["kind"] == "line_span"
    assert build_locator({"page": 2, "headings": ["h"]}, "")["kind"] == "page"
    assert build_locator({"headings": ["h"]}, "")["kind"] == "headings"


# --- text hygiene ------------------------------------------------------------


def test_code_context_prefix_is_stripped_when_the_locator_already_has_the_path() -> (
    None
):
    """The indexer prepends ``# <path>`` so the embedding sees it; the payload
    carries that path in locator.path, so the hit must not repeat it."""
    raw = {
        "coll": {
            "results": [
                {
                    "id": "a.py",
                    "url": "file:///a.py",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.5,
                            "content": {
                                "indexedData": "# src/a.py\nprint(1)",
                                "metadata": {
                                    "start_line": 0,
                                    "end_line": 0,
                                    "file_path": "src/a.py",
                                },
                            },
                        }
                    ],
                }
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    assert payload["documents"][0]["hits"][0]["text"] == "print(1)"


def test_plaintext_context_prefix_is_preserved() -> None:
    """Preserve the canonical search payload for bare path prefixes."""
    raw = {
        "coll": {
            "results": [
                {
                    "id": "runbooks/deploy steps.txt",
                    "url": "file:///runbooks/deploy steps.txt",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.5,
                            "content": {
                                "indexedData": (
                                    "/runbooks/deploy steps.txt\nRollback runbook"
                                ),
                                "metadata": {"file_path": "/runbooks/deploy steps.txt"},
                            },
                        }
                    ],
                }
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    assert (
        payload["documents"][0]["hits"][0]["text"]
        == "/runbooks/deploy steps.txt\nRollback runbook"
    )


def test_text_prefix_is_kept_when_no_file_path_is_known() -> None:
    raw = {
        "coll": {
            "results": [
                {
                    "id": "d",
                    "url": "u",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.5,
                            "content": {"indexedData": "# heading\nbody"},
                        }
                    ],
                }
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    assert payload["documents"][0]["hits"][0]["text"] == "# heading\nbody"


# --- envelope ----------------------------------------------------------------


def test_envelope_carries_schema_counts_and_collections() -> None:
    raw = {
        "a": {"results": [_doc("d1", 0.1)]},
        "b": {"results": []},
    }
    payload = build_search_payload(raw, "hello")

    assert payload["schema"] == "indexed.search/1"
    assert payload["query"] == "hello"
    assert payload["counts"] == {"documents": 1, "hits": 1}
    assert payload["collections"] == ["a", "b"]
    assert payload["collection_errors"] == []


def test_failed_collection_is_reported_not_silently_empty() -> None:
    """E10: a failed collection must read as "index failed", never "0 matches"."""
    raw = {
        "broken": {"error": "index failed"},
        "good": {"results": [_doc("d1", 0.1)]},
    }
    payload = build_search_payload(raw, "q")

    assert payload["collection_errors"] == [
        {"collection": "broken", "error": "index failed"}
    ]
    assert payload["collections"] == ["good"]


def test_chunk_without_text_is_skipped() -> None:
    raw = {
        "coll": {
            "results": [
                {
                    "id": "d1",
                    "url": "u",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.1,
                            "content": {"indexedData": ""},
                        },
                        {
                            "chunkNumber": 1,
                            "score": 0.2,
                            "content": {"indexedData": "real"},
                        },
                    ],
                }
            ]
        }
    }
    payload = build_search_payload(raw, "q")

    assert payload["counts"] == {"documents": 1, "hits": 1}
    assert payload["documents"][0]["hits"][0]["text"] == "real"


def test_a_filename_only_document_is_still_a_name_match() -> None:
    """Filename search is a capability: a document matched by name is emitted.

    Its hit is a document locator whose text is the name — honest as a *name*
    match. What must not happen is that this hit stands in front of a real
    passage of the same document (see ``order_content_first``).
    """
    raw = {
        "code": {
            "results": [
                {
                    "id": "docs/spec/lessons.md",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.2,
                            "content": {"indexedData": "docs/spec/lessons.md"},
                        }
                    ],
                }
            ]
        }
    }

    payload = build_search_payload(raw, "q")

    assert payload["counts"] == {"documents": 1, "hits": 1}
    hit = payload["documents"][0]["hits"][0]
    assert hit["locator"] == {"kind": "document"}
    assert hit["text"] == "docs/spec/lessons.md"


def test_empty_search_returns_the_envelope_with_no_documents() -> None:
    payload = build_search_payload({}, "q")

    assert payload["documents"] == []
    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["collection_errors"] == []


# --- git provenance and filters (#279) ---------------------------------------


def test_git_provenance_is_a_document_fact_only_when_present() -> None:
    """``--git-provenance`` states the commit once per document.

    #279 carried the commit as three keys on every flat row; the grouped
    payload (#297) keeps the same fact where it belongs — on the document,
    beside the url it describes — and says nothing when git did not answer.
    """
    provenance = {
        "commit": "a" * 40,
        "short": "a" * 7,
        "author": "Ann Author",
        "email": "ann@test.com",
        "committedAt": "2026-11-03T10:00:00+01:00",
        "subject": "touch the file",
    }
    raw = {
        "c1": {
            "collectionName": "c1",
            "scoreKind": "cosine",
            "results": [_doc("with-git", 0.9, git=provenance)],
        }
    }

    document = build_search_payload(raw, "q")["documents"][0]
    assert document["git"] == provenance
    assert not {"git_commit", "git_author", "git_committed_at"} & set(document)

    plain = {
        "c1": {
            "collectionName": "c1",
            "scoreKind": "cosine",
            "results": [_doc("no-git", 0.9)],
        }
    }
    assert "git" not in build_search_payload(plain, "q")["documents"][0]


def test_git_line_blame_adds_git_only_when_present() -> None:
    doc = _doc("with-lines", 0.9)
    line_git = {"commit": "b" * 40, "startLine": 12, "endLine": 30}
    doc["matchedChunks"][0]["git"] = line_git
    raw = {"c1": {"scoreKind": "cosine", "results": [doc]}}
    hit = build_search_payload(raw, "q")["documents"][0]["hits"][0]
    assert hit["git"] == line_git
    doc["matchedChunks"][0].pop("git")
    hit = build_search_payload(raw, "q")["documents"][0]["hits"][0]
    assert "git" not in hit


def test_skipped_git_filter_is_reported_not_silent() -> None:
    """A requested filter a collection could not apply must be visible (#279 review).

    The documents still come back (a git problem never empties a search), but
    the envelope names the collection and the ref instead of looking like a
    clean, filtered result set.
    """
    raw = {
        "c1": {
            "collectionName": "c1",
            "scoreKind": "cosine",
            "results": [_doc("alpha", 0.9)],
            "gitFilter": {"ref": "HEAD~1", "applied": False, "reason": "unknown-ref"},
        }
    }

    out = build_search_payload(raw, "q")

    assert [doc["id"] for doc in out["documents"]] == ["alpha"]
    assert out["collection_errors"] == [
        {
            "collection": "c1",
            "error": "changed_since 'HEAD~1' was not applied: the git ref could "
            "not be resolved; results are unfiltered",
        }
    ]


def test_applied_git_filter_adds_no_error() -> None:
    """A filter that ran leaves ``collection_errors`` exactly as before."""
    raw = {
        "c1": {
            "collectionName": "c1",
            "scoreKind": "cosine",
            "results": [_doc("alpha", 0.9)],
            "gitFilter": {"ref": "HEAD~1", "applied": True},
        }
    }

    assert build_search_payload(raw, "q")["collection_errors"] == []


def test_skipped_git_rerank_becomes_a_collection_error() -> None:
    """A re-rank that could not run must not present rows as re-ranked (#144)."""
    raw = {
        "c1": {
            "collectionName": "c1",
            "scoreKind": "cosine",
            "results": [_doc("alpha", 0.9)],
            "gitRerank": {"applied": False, "reason": "no-git-repository"},
        }
    }

    out = build_search_payload(raw, "q")

    assert out["collection_errors"] == [
        {
            "collection": "c1",
            "error": "git re-ranking was not applied: no git repository could be "
            "resolved for the collection; results are ordered by similarity only",
        }
    ]


def test_skipped_git_provenance_becomes_a_collection_error() -> None:
    """A v1 collection cannot attribute; the payload must not stay silent (M7)."""
    raw = {
        "c1": {
            "collectionName": "c1",
            "scoreKind": "l2_squared",
            "results": [_doc("alpha", 0.9)],
            "gitProvenance": {"applied": False, "reason": "v1-engine"},
            "gitLineBlame": {"applied": False, "reason": "v1-engine"},
        }
    }

    out = build_search_payload(raw, "q")

    assert out["collection_errors"] == [
        {
            "collection": "c1",
            "error": "git provenance was not applied: git provenance applies to "
            "v2 collections only; results carry no commit attribution",
        },
        {
            "collection": "c1",
            "error": "git line blame was not applied: git line blame applies to "
            "v2 collections only; hits carry no per-line attribution",
        },
    ]


def test_applied_git_rerank_adds_no_error_and_ranks_on_its_score() -> None:
    """An applied re-rank is silent, and its blended score is the rank basis."""
    raw = {
        "c1": {
            "collectionName": "c1",
            "scoreKind": "git-rerank",
            "results": [_doc("alpha", 0.95), _doc("beta", 0.99)],
            "gitRerank": {"applied": True, "scored": 2},
        }
    }

    out = build_search_payload(raw, "q")

    assert out["collection_errors"] == []
    assert [r["id"] for r in out["documents"]] == ["beta", "alpha"]
    assert {r["score_kind"] for r in out["documents"]} == {"git-rerank"}


def test_freshness_verdicts_reach_the_envelope() -> None:
    """#146 slice 1: the advisory travels with its summary words, per collection."""
    raw = {
        "c1": {
            "collectionName": "c1",
            "scoreKind": "cosine",
            "results": [_doc("alpha", 0.9)],
            "freshness": {
                "status": "stale",
                "reason": "source-changed",
                "filesChanged": 2,
                "summary": "stale — 2 files changed since commit abc1234",
            },
        }
    }

    out = build_search_payload(raw, "q")

    assert out["freshness"] == [
        {
            "collection": "c1",
            "status": "stale",
            "reason": "source-changed",
            "filesChanged": 2,
            "summary": "stale — 2 files changed since commit abc1234",
        }
    ]


def test_no_freshness_key_when_the_advisory_was_not_requested() -> None:
    raw = {"c1": {"collectionName": "c1", "scoreKind": "cosine", "results": []}}

    assert "freshness" not in build_search_payload(raw, "q")


# --- result identity (#109 slice 1) ------------------------------------------
#
# Every document now states *who it is* in human terms: `document_label` plus the
# `label_source` that makes the choice auditable. The fields are additive — the
# existing keys keep their names, types and order — and a relative `url` is only
# resolved when the collection's reader gives a real http(s) base.


def _identity_doc(
    doc_id: str,
    *,
    url: str | None = None,
    path: str | None = None,
    text: str = "some matched text",
    headings: tuple[str, ...] | None = None,
) -> dict:
    content: dict = {"indexedData": text}
    if headings is not None:
        content["metadata"] = {"headings": list(headings)}
    doc: dict = {
        "id": doc_id,
        "matchedChunks": [{"chunkNumber": 1, "score": 0.9, "content": content}],
    }
    if url is not None:
        doc["url"] = url
    if path is not None:
        doc["path"] = path
    return doc


def test_document_label_prefers_the_matched_heading() -> None:
    raw = {
        "notes-v2": {
            "scoreKind": "cosine",
            "sourceType": "outline",
            "results": [
                _identity_doc(
                    "page-42",
                    url="https://outline.example/page-42",
                    headings=("Rerank", "Cross-engine relevance"),
                )
            ],
        }
    }

    document = build_search_payload(raw, "q")["documents"][0]

    assert document["document_label"] == "Cross-engine relevance"
    assert document["label_source"] == "heading"
    # Additive only: the existing identity keys are untouched.
    assert document["id"] == "page-42"
    assert document["url"] == "https://outline.example/page-42"


def test_document_label_falls_back_to_the_path_basename() -> None:
    raw = {
        "src": {
            "results": [
                _identity_doc(
                    "src/indexed/utils/relevance.py",
                    url="file:///repo/src/indexed/utils/relevance.py",
                    path="/repo/src/indexed/utils/relevance.py",
                )
            ]
        }
    }

    document = build_search_payload(raw, "q")["documents"][0]

    assert document["document_label"] == "relevance.py"
    assert document["label_source"] == "path"


def test_document_label_falls_back_to_the_document_id() -> None:
    raw = {"src": {"results": [_identity_doc("page-42")]}}

    document = build_search_payload(raw, "q")["documents"][0]

    assert document["document_label"] == "page-42"
    assert document["label_source"] == "id"


def test_relative_document_url_resolves_against_the_collection_source_url() -> None:
    raw = {
        "jira": {
            "sourceUrl": "https://example.atlassian.net",
            "results": [_identity_doc("ABC-1", url="browse/ABC-1")],
        }
    }

    document = build_search_payload(raw, "q")["documents"][0]

    assert document["url"] == "https://example.atlassian.net/browse/ABC-1"


def test_relative_document_url_without_a_base_stays_relative() -> None:
    raw = {"src": {"results": [_identity_doc("page-42", url="page-42")]}}

    document = build_search_payload(raw, "q")["documents"][0]

    assert document["url"] == "page-42"


def test_document_label_is_stripped_of_control_characters() -> None:
    raw = {
        "src": {
            "results": [_identity_doc("d", headings=("Re\x1b[31mlease\x07 notes",))]
        }
    }

    document = build_search_payload(raw, "q")["documents"][0]

    assert document["document_label"] == "Release notes"


def test_document_label_ignores_the_v1_store_path_when_no_locator_path_is_hoisted() -> (
    None
):
    raw = {
        "jira": {
            "results": [
                {
                    "id": "42",
                    "url": "https://wiki.example/pages/42",
                    "path": "jira/documents/42.json",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.9,
                            "content": {"indexedData": "first chunk"},
                        },
                        {
                            "chunkNumber": 2,
                            "score": 0.8,
                            "content": {"indexedData": "second chunk"},
                        },
                    ],
                }
            ]
        }
    }

    document = build_search_payload(raw, "q")["documents"][0]

    assert document["document_label"] == "42"
    assert document["url"] == "https://wiki.example/pages/42"
    assert "path" not in document


def test_references_are_admitted_best_first_within_the_payload_ceiling() -> None:
    """A reference is optional payload; the documented size promise is not.

    A bounded fallback already near the ceiling must still return, and the hits a
    caller is most likely to follow are the ones that keep their handle.
    """
    import json

    from indexed.mcp.formatting import MAX_PAYLOAD_BYTES, _admit_references

    # A payload that is already ~49.4 kB: room for a few references, not all.
    payload = {"schema": "indexed.search/1", "documents": [{"text": "x" * 49_000}]}
    hits = [{"relevance": round(0.9 - i / 100, 2)} for i in range(20)]
    pending = [(hit, f"iref1.{'a' * 32}{i:02d}") for i, hit in enumerate(hits)]

    _admit_references(payload, pending)

    assert len(json.dumps(payload)) <= MAX_PAYLOAD_BYTES
    admitted = [i for i, hit in enumerate(hits) if "ref" in hit]
    dropped = [i for i, hit in enumerate(hits) if "ref" not in hit]
    assert admitted, "at least the best hit must keep its handle"
    assert dropped, "the fixture must leave something out, or this proves nothing"
    assert max(admitted) < min(dropped), "admission must be best-first"


def test_every_hit_carries_a_reference_when_the_payload_is_small() -> None:
    import json

    from indexed.mcp.formatting import MAX_PAYLOAD_BYTES

    raw = {
        "coll": {
            "sourceType": "localFiles",
            "results": [
                {
                    "id": f"d{i}",
                    "url": f"file:///d{i}.py",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 1.0 - i / 100,
                            "content": {"indexedData": "short text"},
                        }
                    ],
                }
                for i in range(10)
            ],
        }
    }
    payload = build_search_payload(raw, "q")
    assert len(json.dumps(payload)) <= MAX_PAYLOAD_BYTES
    assert all("ref" in hit for doc in payload["documents"] for hit in doc["hits"])


def _big_raw(documents: int, *, text_chars: int = 2_000) -> dict:
    """A collection whose answer is too large to carry its own hit handles."""
    return {
        "coll": {
            "sourceType": "localFiles",
            "results": [
                {
                    "id": f"d{i}",
                    "url": f"file:///d{i}.py",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 1.0 - i / 1000,
                            "content": {"indexedData": "x" * text_chars},
                        }
                    ],
                }
                for i in range(documents)
            ],
        }
    }


def test_a_payload_over_the_ceiling_says_every_handle_was_dropped() -> None:
    """Silent handle loss is the bug: 154 hits kept a `chunk` and lost their `ref`.

    Measured on the dogfood scope before the fix: ``--limit 50`` returned 154
    hits, all with ``chunk``, none with ``ref``. ``docs/reference/search-output.md``
    said a `ref` is "present whenever `chunk` is" and that a hit without one can be
    re-run for — and neither was true, because the payload was already past the
    ceiling before the first handle was offered. The payload must say so.
    """
    import json

    from indexed.mcp.formatting import MAX_PAYLOAD_BYTES

    payload = build_search_payload(_big_raw(60), "q")
    hits = [hit for doc in payload["documents"] for hit in doc["hits"]]

    assert len(json.dumps(payload)) > MAX_PAYLOAD_BYTES, (
        "fixture must exceed the ceiling"
    )
    assert hits and all("chunk" in hit for hit in hits)
    assert not any("ref" in hit for hit in hits)
    assert payload.get("refs") == {"admitted": 0, "omitted": len(hits)}


def test_a_partial_admission_names_admitted_and_omitted() -> None:
    """When some handles fit, the payload names how many of each."""
    import json

    from indexed.mcp.formatting import MAX_PAYLOAD_BYTES

    payload = {"schema": "indexed.search/1", "documents": [{"text": "x" * 49_000}]}
    hits = [{"relevance": round(0.9 - i / 100, 2)} for i in range(20)]
    pending = [(hit, f"iref1.{'a' * 32}{i:02d}") for i, hit in enumerate(hits)]

    from indexed.mcp.formatting import _admit_references

    _admit_references(payload, pending)

    assert len(json.dumps(payload)) <= MAX_PAYLOAD_BYTES
    with_ref = [hit for hit in hits if "ref" in hit]
    without = [hit for hit in hits if "ref" not in hit]
    assert with_ref and without, (
        "the fixture must split the set, or this proves nothing"
    )
    assert payload["refs"] == {"admitted": len(with_ref), "omitted": len(without)}


def test_no_refs_block_when_every_hit_keeps_its_handle() -> None:
    """An ordinary answer is byte-identical: the notice exists only for a loss."""
    payload = build_search_payload(_big_raw(3, text_chars=200), "q")
    hits = [hit for doc in payload["documents"] for hit in doc["hits"]]
    assert hits and all("ref" in hit for hit in hits)
    assert "refs" not in payload
