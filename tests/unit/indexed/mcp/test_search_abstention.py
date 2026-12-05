"""Zero-match must abstain — the relevance floor is a product default (#397).

`indexed.search/1` used to be unable to say "nothing here clears the bar": with
no floor, FAISS returns the nearest `max_docs` documents for any query text, so
an unanswerable question looked exactly like an answered one. The floor that
decides abstention is measured in *unified relevance* (`utils/relevance.py`), the
one space both engines agree on, and its default is the M2 golden set's frozen
`abstention_floor` — the number every published M2 ranking number was measured
with. This suite pins the three distinguishable outcomes (abstained, nothing
matched, a failed source) plus the opt-out.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

import indexed.mcp.server as server_module
import indexed.mcp.tools as tools_module
from indexed.cli.knowledge.commands import search as search_cmd
from indexed.core.v1.config_models import CoreV1SearchConfig
from indexed.mcp.formatting import apply_relevance_floor, build_search_payload

pytestmark = pytest.mark.unit

QUERY = "what is the refund policy for annual enterprise plans"

#: An unanswerable probe against the M2 acceptance scope: every nearest
#: neighbour is far away. Squared-L2 1.6392 is the best hit measured there,
#: unified relevance 0.1804 — nowhere near the 0.60 floor.
RAW_WEAK = {
    "wiki": {
        "collectionName": "wiki",
        "sourceType": "localFiles",
        "results": [
            {
                "id": "onboarding/deploy-checklist.md",
                "url": "file:///repo/wiki/onboarding/deploy-checklist.md",
                "matchedChunks": [
                    {
                        "chunkNumber": 2,
                        "score": 1.6392,
                        "content": {
                            "indexedData": "## Rollback\n\nDrain the node, then redeploy.",
                            "metadata": {"headings": ["Deploy", "Rollback"]},
                        },
                    }
                ],
            }
        ],
    },
    "code": {
        "collectionName": "code",
        "sourceType": "localFiles",
        "results": [
            {
                "id": "session.py",
                "url": "file:///repo/code/session.py",
                "matchedChunks": [
                    {
                        "chunkNumber": 1,
                        "score": 1.9567,
                        "content": {
                            "indexedData": "def load_session(path): ...",
                            "metadata": {"start_line": 12, "end_line": 20},
                        },
                    }
                ],
            }
        ],
    },
}

#: The answered probe from the same scope: best squared-L2 0.377 (relevance
#: 0.8115) and a second hit at 1.6392 that must not survive the floor.
RAW_MIXED = {
    "wiki": {
        "collectionName": "wiki",
        "sourceType": "localFiles",
        "results": [
            {
                "id": "security/signing-key-rotation.md",
                "url": "file:///repo/wiki/security/signing-key-rotation.md",
                "matchedChunks": [
                    {
                        "chunkNumber": 3,
                        "score": 0.377,
                        "content": {
                            "indexedData": "## Overlap window\n\nKeep the old JWKS public for one hour.",
                            "metadata": {"headings": ["Rotation", "Overlap window"]},
                        },
                    },
                    {
                        "chunkNumber": 4,
                        "score": 1.6392,
                        "content": {
                            "indexedData": "## Unrelated footer\n\nContact the platform team.",
                            "metadata": {"headings": ["Rotation", "Footer"]},
                        },
                    },
                ],
            }
        ],
    }
}


def _statuses(*names: str) -> list[Any]:
    statuses = []
    for name in names:
        status = Mock()
        status.name = name
        status.indexers = ["default"]
        status.source_type = "localFiles"
        statuses.append(status)
    return statuses


# --- the floor itself ---------------------------------------------------------


def test_floor_keeps_what_clears_it_and_drops_what_does_not() -> None:
    outcome = apply_relevance_floor(RAW_MIXED, 0.6)

    chunks = outcome.results["wiki"]["results"][0]["matchedChunks"]
    assert [chunk["score"] for chunk in chunks] == [0.377]
    assert outcome.rejected_hits == 1
    assert outcome.abstained is False


def test_all_below_floor_abstains_with_empty_documents_and_zero_hits() -> None:
    outcome = apply_relevance_floor(RAW_WEAK, 0.6)

    assert outcome.abstained is True
    payload = build_search_payload(
        outcome.results,
        QUERY,
        sources=[
            {"collection": "wiki", "status": "ok"},
            {"collection": "code", "status": "ok"},
        ],
        min_relevance=0.6,
        abstained=outcome.abstained,
    )

    assert payload["documents"] == []
    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["abstained"] is True
    assert payload["min_relevance"] == 0.6
    # A healthy source that simply matched nothing is still `ok`, not an error:
    # abstention is an answer, not a failure.
    assert [source["status"] for source in payload["sources"]] == ["ok", "ok"]
    assert payload["collection_errors"] == []


def test_no_candidates_is_not_an_abstention() -> None:
    """Nothing matched at all is the fourth outcome, not the third."""
    empty = {
        "wiki": {
            "collectionName": "wiki",
            "sourceType": "localFiles",
            "results": [
                {
                    "id": "onboarding/deploy-checklist.md",
                    "url": "file:///repo/wiki/onboarding/deploy-checklist.md",
                    "matchedChunks": [],
                }
            ],
        }
    }

    outcome = apply_relevance_floor(empty, 0.6)

    assert outcome.abstained is False
    payload = build_search_payload(
        outcome.results, QUERY, min_relevance=0.6, abstained=outcome.abstained
    )
    assert payload["documents"] == []
    assert payload["abstained"] is False


def test_failed_collection_stays_a_failure_and_is_not_an_abstention() -> None:
    failed = {"code": {"error": "Index file is missing"}}

    outcome = apply_relevance_floor(failed, 0.6)

    assert outcome.abstained is False
    payload = build_search_payload(
        outcome.results,
        QUERY,
        sources=[{"collection": "code", "status": "ok"}],
        min_relevance=0.6,
        abstained=outcome.abstained,
    )
    assert payload["abstained"] is False
    assert [source["status"] for source in payload["sources"]] == ["failed"]
    assert payload["collection_errors"] == [
        {"collection": "code", "error": "Index file is missing"}
    ]


def test_abstention_does_not_mask_a_partial_failure() -> None:
    """An abstention and a dead source at once: both must reach the consumer.

    The floor answers "no evidence" for the healthy collections; it must not
    swallow the collection that could not answer at all. A consumer seeing
    ``documents: 0`` has to learn *why* — below the bar, or never searched.
    """
    partially_failed = {
        **RAW_WEAK,
        "code": {"error": "No FAISS index found at 'code/indexes/indexer.faiss'"},
    }

    outcome = apply_relevance_floor(partially_failed, 0.6)

    assert outcome.abstained is True
    payload = build_search_payload(
        outcome.results,
        QUERY,
        sources=[
            {"collection": "wiki", "status": "ok"},
            {"collection": "code", "status": "ok"},
        ],
        min_relevance=0.6,
        abstained=outcome.abstained,
    )

    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["abstained"] is True
    # The dead source is still named — abstention is not a substitute for it.
    assert [source["status"] for source in payload["sources"]] == ["ok", "failed"]
    assert payload["collection_errors"] == [
        {
            "collection": "code",
            "error": "No FAISS index found at 'code/indexes/indexer.faiss'",
        }
    ]


def test_no_floor_leaves_the_payload_shape_alone() -> None:
    """Absent floor => no marker keys; the eval harness and older callers see
    exactly the pre-#397 payload."""
    payload = build_search_payload(RAW_MIXED, QUERY)

    assert "abstained" not in payload
    assert "min_relevance" not in payload
    assert payload["counts"]["hits"] == 2


def test_zero_disables_the_floor() -> None:
    outcome = apply_relevance_floor(RAW_WEAK, 0.0)

    assert outcome.abstained is False
    assert outcome.rejected_hits == 0
    assert outcome.results["code"]["results"][0]["matchedChunks"][0]["score"] == 1.9567


def test_floor_uses_unified_relevance_not_raw_score() -> None:
    """One floor must mean the same thing on both engines: v1 reports a
    squared-L2 distance (lower is better, 1-s/2), v2 a cosine (higher is
    better). Raw 0.7 is a WEAK v1 hit and a strong cosine hit."""
    mixed = {
        "legacy-v1": {
            "collectionName": "legacy-v1",
            "sourceType": "localFiles",
            "results": [
                {
                    "id": "weak-v1.md",
                    "url": "file:///repo/weak-v1.md",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 1.1,
                            "content": {"indexedData": "a", "metadata": {}},
                        }
                    ],
                },
                {
                    "id": "ok-v1.md",
                    "url": "file:///repo/ok-v1.md",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.7,
                            "content": {"indexedData": "b", "metadata": {}},
                        }
                    ],
                },
            ],
        },
        "modern-v2": {
            "collectionName": "modern-v2",
            "sourceType": "outline",
            "scoreKind": "cosine",
            "results": [
                {
                    "id": "ok-v2",
                    "url": "https://outline.example/ok",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.62,
                            "content": {"indexedData": "c", "metadata": {}},
                        }
                    ],
                },
                {
                    "id": "weak-v2",
                    "url": "https://outline.example/weak",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.5,
                            "content": {"indexedData": "d", "metadata": {}},
                        }
                    ],
                },
            ],
        },
    }

    outcome = apply_relevance_floor(mixed, 0.6)

    assert [document["id"] for document in outcome.results["legacy-v1"]["results"]] == [
        "ok-v1.md"
    ]
    assert [document["id"] for document in outcome.results["modern-v2"]["results"]] == [
        "ok-v2"
    ]


def test_the_cost_of_the_floor_is_reported() -> None:
    """An abstention must say how much evidence it hid (#: the 0.6 cliff).

    ``abstained: true`` alone cannot tell a well-calibrated refusal (everything
    far away) from a miscalibrated one (the answer was the next band down).
    The payload carries the count of hits the floor removed and the best
    relevance among them, so a consumer can read the second case as "the floor
    was the reason, and here is how close it was".
    """
    outcome = apply_relevance_floor(RAW_WEAK, 0.45)

    payload = build_search_payload(
        outcome.results,
        QUERY,
        min_relevance=0.45,
        abstained=outcome.abstained,
        suppressed_hits=outcome.rejected_hits,
        suppressed_documents=outcome.rejected_documents,
        top_suppressed_relevance=outcome.top_rejected_relevance,
    )

    # RAW_WEAK holds two documents (one hit each) at relevance 0.1804 / 0.0217.
    assert payload["abstained"] is True
    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["suppressed_hits"] == 2
    assert payload["suppressed_documents"] == 2
    assert payload["top_suppressed_relevance"] == 0.1804


def test_a_partial_floor_reports_both_what_it_kept_and_what_it_dropped() -> None:
    """The cost is stated on an answered search too, not only on an abstention."""
    outcome = apply_relevance_floor(RAW_MIXED, 0.6)

    # RAW_MIXED: one document, two chunks — 0.8115 kept, 0.1804 dropped. The
    # document survives on its strong chunk, so no document is lost here.
    assert outcome.rejected_hits == 1
    assert outcome.rejected_documents == 0

    payload = build_search_payload(
        outcome.results,
        QUERY,
        min_relevance=0.6,
        abstained=outcome.abstained,
        suppressed_hits=outcome.rejected_hits,
        suppressed_documents=outcome.rejected_documents,
        top_suppressed_relevance=outcome.top_rejected_relevance,
    )

    assert payload["abstained"] is False
    assert payload["counts"]["documents"] == 1
    assert payload["suppressed_hits"] == 1
    assert payload["suppressed_documents"] == 0
    assert payload["top_suppressed_relevance"] == 0.1804


def test_a_document_whose_every_hit_is_suppressed_is_counted_as_lost() -> None:
    """Documents are counted separately: a whole document can vanish, and the
    payload says so rather than leaving the reader to subtract."""
    outcome = apply_relevance_floor(RAW_MIXED, 0.9)

    assert outcome.rejected_hits == 2
    assert outcome.rejected_documents == 1
    assert outcome.top_rejected_relevance == 0.8115
    assert outcome.abstained is True


def test_a_document_hidden_by_the_floor_and_empty_text_is_counted_once() -> None:
    """The counter and the payload must apply one keep rule.

    A document can hold a hit that clears the floor but carries no text — the
    payload skips it — beside a hit the floor removed. The document vanishes
    either way, and it is counted as floor-suppressed exactly when the floor
    removed at least one of its hits, so `counts.documents` plus
    `suppressed_documents` never disagrees with what the payload shows.
    """
    raw = {
        "wiki": {
            "collectionName": "wiki",
            "sourceType": "localFiles",
            "results": [
                {
                    "id": "empty-text.md",
                    "url": "file:///repo/wiki/empty-text.md",
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": 0.377,
                            "content": {"indexedData": "", "metadata": {}},
                        },
                        {
                            "chunkNumber": 2,
                            "score": 1.6392,
                            "content": {
                                "indexedData": "below the floor",
                                "metadata": {},
                            },
                        },
                    ],
                }
            ],
        }
    }

    outcome = apply_relevance_floor(raw, 0.6)

    assert outcome.rejected_hits == 1
    assert outcome.rejected_documents == 1
    payload = build_search_payload(
        outcome.results,
        QUERY,
        min_relevance=0.6,
        abstained=outcome.abstained,
        suppressed_hits=outcome.rejected_hits,
        suppressed_documents=outcome.rejected_documents,
        top_suppressed_relevance=outcome.top_rejected_relevance,
    )
    assert payload["documents"] == []
    assert payload["suppressed_documents"] == 1


def test_a_filename_chunk_cannot_answer_a_query_its_passages_missed() -> None:
    """The measured real-corpus case: three results, every hit a file path.

    On the dogfood scope, ``"abstention floor is not applied"`` matched each
    document's synthetic chunk 0 — the file path — at relevance 0.7676 while the
    passages that explain the floor sat at 0.4315. That node is a near-pure
    vector (the query terms *are* the file name), so it cleared the floor the
    passages could not, and the search answered "3 documents" with three file
    names and no text. An identity node is not evidence: the honest answer is
    the abstention, with the passages counted as the floor's cost.
    """
    raw = {
        "code": {
            "collectionName": "code",
            "sourceType": "localFiles",
            "results": [
                {
                    "id": "docs/spec/eval/abstention-floor-2026-12-02.md",
                    "path": "/repo/docs/spec/eval/abstention-floor-2026-12-02.md",
                    "url": "file:///repo/docs/spec/eval/abstention-floor-2026-12-02.md",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.4647,
                            "content": {
                                "indexedData": "docs/spec/eval/abstention-floor-2026-12-02.md"
                            },
                        },
                        {
                            "chunkNumber": 8,
                            "score": 1.1371,
                            "content": {
                                "indexedData": "The abstention floor on a real corpus > The answer",
                                "metadata": {
                                    "headings": [
                                        "The abstention floor on a real corpus"
                                    ]
                                },
                            },
                        },
                    ],
                }
            ],
        }
    }

    outcome = apply_relevance_floor(raw, 0.45)

    assert outcome.abstained is True
    assert outcome.results["code"]["results"] == []
    # Only the passage is a candidate, and it is what the floor withheld.
    assert outcome.rejected_hits == 1
    assert outcome.top_rejected_relevance == pytest.approx(0.4315, abs=1e-4)


def test_a_passage_survives_beside_the_identity_node_of_its_document() -> None:
    """Dropping the identity node must not cost the document its real evidence."""
    raw = {
        "code": {
            "collectionName": "code",
            "sourceType": "localFiles",
            "results": [
                {
                    "id": "docs/spec/lessons.md",
                    "path": "/repo/docs/spec/lessons.md",
                    "matchedChunks": [
                        {
                            "chunkNumber": 0,
                            "score": 0.2,
                            "content": {"indexedData": "docs/spec/lessons.md"},
                        },
                        {
                            "chunkNumber": 4,
                            "score": 0.3,
                            "content": {
                                "indexedData": "A chunk is a retrieval unit, so the chunker decides what can be found",
                                "metadata": {"headings": ["Lessons"]},
                            },
                        },
                    ],
                }
            ],
        }
    }

    outcome = apply_relevance_floor(raw, 0.45)
    payload = build_search_payload(outcome.results, QUERY)

    assert payload["counts"] == {"documents": 1, "hits": 1}
    assert payload["documents"][0]["hits"][0]["text"].startswith(
        "A chunk is a retrieval unit"
    )


def test_a_disabled_floor_reports_no_cost_and_no_floor() -> None:
    """With the floor off nothing was withheld, so neither the floor nor its
    cost may appear — the pre-#397 shape stays exactly as it was."""
    outcome = apply_relevance_floor(RAW_MIXED, 0)

    payload = build_search_payload(
        outcome.results,
        QUERY,
        min_relevance=None,
        abstained=outcome.abstained,
        suppressed_hits=outcome.rejected_hits,
        suppressed_documents=outcome.rejected_documents,
        top_suppressed_relevance=outcome.top_rejected_relevance,
    )

    assert "min_relevance" not in payload
    assert "abstained" not in payload
    assert "suppressed_hits" not in payload
    assert "suppressed_documents" not in payload
    assert "top_suppressed_relevance" not in payload


# --- configuration default ----------------------------------------------------


def test_product_default_is_measured_on_a_real_corpus_not_the_frozen_harness_floor() -> (
    None
):
    """The product default and the M2 floor are two different numbers, on purpose.

    Until the real-corpus measurement (``docs/spec/eval/abstention-floor-2026-12-02.md``)
    the shipped default was pinned to ``eval/m2/cases.json``'s
    ``abstention_floor``, so one number decided two different judgments. On the
    M2 synthetic corpus that floor leaks no unanswerable probe; on a real
    corpus (the dogfood scope: wiki + GitHub issues + this repo) it abstained on
    ten of ten answerable queries, because real relevance bands sit ~0.05-0.13
    lower. The harness keeps its frozen constant and applies it itself
    (``indexed.eval.mixed_scope`` passes ``golden.abstention_floor`` explicitly),
    so the published MRR stays comparable; the product default is the measured
    real-corpus value. If either moves, this fails and both have to be
    re-justified.
    """
    cases = Path(__file__).resolve().parents[4] / "eval" / "m2" / "cases.json"
    frozen = json.loads(cases.read_text(encoding="utf-8"))["abstention_floor"]

    # The harness's own constant is frozen before any variant ran.
    assert frozen == 0.6
    # The product default is the midpoint of the measured real-corpus gap
    # (strongest non-answer 0.4202, weakest answer 0.4714).
    assert CoreV1SearchConfig().min_relevance == 0.45
    assert CoreV1SearchConfig().min_relevance < frozen


def test_min_relevance_bounds() -> None:
    assert CoreV1SearchConfig(min_relevance=0.0).min_relevance == 0.0
    assert CoreV1SearchConfig(min_relevance=1.0).min_relevance == 1.0
    with pytest.raises(ValidationError):
        CoreV1SearchConfig(min_relevance=1.5)
    with pytest.raises(ValidationError):
        CoreV1SearchConfig(min_relevance=-0.1)


# --- surface 1: the CLI -------------------------------------------------------

runner = CliRunner()


@pytest.fixture(autouse=True)
def _patch_runtime_context():
    mock_config = MagicMock()
    mock_config.resolve_storage_mode.return_value = "global"
    mock_config.get_workspace_preference.return_value = None
    mock_config.store.read.return_value = {}
    ctx = type(
        "MockCtx",
        (),
        {
            "collections_path": Path("/tmp/test-collections"),
            "mode": "global",
            "config_service": mock_config,
        },
    )()
    with (
        patch(
            "indexed.cli.composition.resolve_collections_context",
            side_effect=lambda *args, **kwargs: ctx,
        ),
        patch(
            "indexed.cli.utils.storage_info.display_storage_mode_for_command",
            lambda *args, **kwargs: None,
        ),
    ):
        yield


def _patch_search_command(monkeypatch, raw: dict[str, Any]) -> None:
    monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: _statuses(*raw))
    monkeypatch.setattr(search_cmd, "svc_search", lambda query, configs, **kw: raw)
    monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
    monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
    monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: Mock())


def test_cli_json_abstains_on_an_unanswerable_query(monkeypatch) -> None:
    """The shipped default (no flags, no config file) is the honest one."""
    _patch_search_command(monkeypatch, RAW_WEAK)

    result = runner.invoke(search_cmd.app, [QUERY, "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["documents"] == []
    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["abstained"] is True
    # The payload states the floor actually applied — the configured default.
    assert payload["min_relevance"] == CoreV1SearchConfig().min_relevance
    assert payload["collection_errors"] == []
    assert [source["status"] for source in payload["sources"]] == ["ok", "ok"]


def test_cli_min_relevance_zero_opts_out(monkeypatch) -> None:
    _patch_search_command(monkeypatch, RAW_WEAK)

    result = runner.invoke(search_cmd.app, [QUERY, "--json", "--min-relevance", "0"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["counts"]["hits"] == 2
    assert "abstained" not in payload


def test_cli_human_output_does_not_list_rejected_hits(monkeypatch) -> None:
    _patch_search_command(monkeypatch, RAW_WEAK)

    result = runner.invoke(search_cmd.app, [QUERY])

    assert result.exit_code == 0, result.output
    assert "deploy-checklist" not in result.output
    assert "session.py" not in result.output
    assert "relevance floor" in result.output


# --- surface 2: the MCP tool --------------------------------------------------


def _mcp_search_tool():
    return asyncio.run(server_module.mcp.get_tool("search"))


def run_async(coro_or_result):
    if asyncio.iscoroutine(coro_or_result):
        return asyncio.run(coro_or_result)
    return coro_or_result


def _mock_search_config(**overrides: Any) -> MagicMock:
    cfg = MagicMock()
    cfg.max_docs = 10
    cfg.max_chunks = 30
    cfg.score_threshold = None
    # The shipped default, not a literal: this mock stands in for the resolved
    # config, so tests that compare the CLI with the MCP surface agree on the
    # floor only when both read the same number (the real default).
    cfg.min_relevance = CoreV1SearchConfig().min_relevance
    cfg.include_full_text = False
    cfg.include_all_chunks = False
    cfg.include_matched_chunks = True
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def test_mcp_search_abstains_at_the_configured_floor(scoped, mcp_status) -> None:
    with (
        patch.object(
            tools_module, "svc_search", return_value=json.loads(json.dumps(RAW_WEAK))
        ),
        patch.object(
            tools_module,
            "svc_status",
            return_value=[
                mcp_status("wiki", number_of_documents=None),
                mcp_status("code", number_of_documents=None),
            ],
        ),
        patch.object(server_module, "_get_config", return_value=_mock_search_config()),
    ):
        ctx = scoped("wiki", "code")
        payload = run_async(_mcp_search_tool().fn(QUERY, ctx=ctx))

    assert payload["documents"] == []
    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["abstained"] is True
    assert payload["collection_errors"] == []


def test_mcp_search_with_zero_floor_keeps_the_hits(scoped, mcp_status) -> None:
    with (
        patch.object(
            tools_module, "svc_search", return_value=json.loads(json.dumps(RAW_WEAK))
        ),
        patch.object(
            tools_module,
            "svc_status",
            return_value=[
                mcp_status("wiki", number_of_documents=None),
                mcp_status("code", number_of_documents=None),
            ],
        ),
        patch.object(
            server_module,
            "_get_config",
            return_value=_mock_search_config(min_relevance=0.0),
        ),
    ):
        ctx = scoped("wiki", "code")
        payload = run_async(_mcp_search_tool().fn(QUERY, ctx=ctx))

    assert payload["counts"]["hits"] == 2
    assert "abstained" not in payload


# --- surface 2b: the per-call floor on the MCP tools ---------------------------


def _two_sources_status(mcp_status):
    return [
        mcp_status("wiki", number_of_documents=None),
        mcp_status("code", number_of_documents=None),
    ]


def _call_search_with_floor(
    floor: Any, raw: dict[str, Any], statuses: list[Any], ctx: Any, **cfg: Any
) -> dict[str, Any]:
    with (
        patch.object(
            tools_module, "svc_search", return_value=json.loads(json.dumps(raw))
        ),
        patch.object(tools_module, "svc_status", return_value=statuses),
        patch.object(
            server_module, "_get_config", return_value=_mock_search_config(**cfg)
        ),
    ):
        return run_async(_mcp_search_tool().fn(QUERY, min_relevance=floor, ctx=ctx))


def test_mcp_search_per_call_floor_tightens_without_a_restart(
    scoped, mcp_status
) -> None:
    """One call can raise the floor: 0.8115 clears the configured 0.6 but not 0.9.

    Before the per-call argument the only way to tighten the floor for one
    query was to restart the server with a different config env var.
    """
    payload = _call_search_with_floor(
        0.9, RAW_MIXED, _two_sources_status(mcp_status), scoped("wiki", "code")
    )

    assert payload["documents"] == []
    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["abstained"] is True
    # The effective floor is reported in the one field a consumer reads:
    # it cannot tell a CLI floor from an MCP floor, and does not need to.
    assert payload["min_relevance"] == 0.9
    assert [source["status"] for source in payload["sources"]] == ["ok", "ok"]
    assert payload["collection_errors"] == []


def test_mcp_search_per_call_zero_opts_out_while_config_is_point_six(
    scoped, mcp_status
) -> None:
    """`0` on one call returns the pre-#397 nearest neighbours; config stays 0.6."""
    payload = _call_search_with_floor(
        0, RAW_WEAK, _two_sources_status(mcp_status), scoped("wiki", "code")
    )

    assert payload["counts"] == {"documents": 2, "hits": 2}
    assert "abstained" not in payload
    assert "min_relevance" not in payload


def test_mcp_search_without_the_argument_keeps_the_configured_floor(
    scoped, mcp_status
) -> None:
    """Omitted means the configured default — the pre-existing behaviour."""
    payload = _call_search_with_floor(
        None, RAW_MIXED, _two_sources_status(mcp_status), scoped("wiki", "code")
    )

    assert payload["counts"]["hits"] == 1
    assert payload["min_relevance"] == CoreV1SearchConfig().min_relevance
    assert payload["abstained"] is False


@pytest.mark.parametrize("bad", [1.5, -0.1])
def test_mcp_search_per_call_out_of_range_is_an_error_envelope(
    bad: float, scoped, mcp_status
) -> None:
    """A bad value is the documented envelope, not a traceback and not a search."""
    with (
        patch.object(tools_module, "svc_search") as search,
        patch.object(
            tools_module, "svc_status", return_value=_two_sources_status(mcp_status)
        ),
        patch.object(server_module, "_get_config", return_value=_mock_search_config()),
    ):
        ctx = scoped("wiki", "code")
        payload = run_async(_mcp_search_tool().fn(QUERY, min_relevance=bad, ctx=ctx))

    assert payload == {
        "error": "min_relevance must be between 0 and 1",
        "type": "MCPError",
    }
    search.assert_not_called()


def test_mcp_search_collection_honours_the_per_call_floor(scoped, mcp_status) -> None:
    """`search_collection` is the same search, so it takes the same argument."""
    tool = run_async(server_module.mcp.get_tool("search_collection"))
    with (
        patch.object(
            tools_module, "svc_search", return_value=json.loads(json.dumps(RAW_MIXED))
        ),
        patch.object(
            tools_module,
            "svc_status",
            return_value=_two_sources_status(mcp_status)[:1],
        ),
        patch.object(server_module, "_get_config", return_value=_mock_search_config()),
    ):
        ctx = scoped("wiki")
        payload = run_async(tool.fn("wiki", QUERY, min_relevance=0.9, ctx=ctx))

    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["abstained"] is True
    assert payload["min_relevance"] == 0.9


def test_mcp_search_collection_per_call_out_of_range_is_an_error_envelope(
    scoped,
) -> None:
    scoped_ctx = scoped
    tool = run_async(server_module.mcp.get_tool("search_collection"))
    with (
        patch.object(tools_module, "svc_search") as search,
        patch.object(server_module, "_get_config", return_value=_mock_search_config()),
    ):
        ctx = scoped_ctx("wiki")
        payload = run_async(tool.fn("wiki", QUERY, min_relevance=2, ctx=ctx))

    assert payload == {
        "error": "min_relevance must be between 0 and 1",
        "type": "MCPError",
    }
    search.assert_not_called()


def test_mcp_search_per_call_floor_is_reported_when_no_source_is_searchable(
    scoped, mcp_status
) -> None:
    """The empty-config branch reports the floor too — and the *per-call* one.

    Every selected source unusable means no search runs, but the payload still
    states the floor that would have applied; hardcoding the config value there
    would report a floor the call did not use.
    """
    status_mock, scoped_ctx = mcp_status, scoped
    unusable = []
    for name in ("wiki", "code"):
        status = status_mock(name, number_of_documents=None)
        status.indexers = []
        unusable.append(status)
    with (
        patch.object(tools_module, "svc_search") as search,
        patch.object(tools_module, "svc_status", return_value=unusable),
        patch.object(server_module, "_get_config", return_value=_mock_search_config()),
    ):
        ctx = scoped_ctx("wiki", "code")
        payload = run_async(_mcp_search_tool().fn(QUERY, min_relevance=0.9, ctx=ctx))

    assert payload["documents"] == []
    assert payload["min_relevance"] == 0.9
    search.assert_not_called()


# --- parity -------------------------------------------------------------------


def test_cli_and_mcp_abstained_payloads_agree(monkeypatch, scoped, mcp_status) -> None:
    _patch_search_command(monkeypatch, RAW_WEAK)
    cli = json.loads(runner.invoke(search_cmd.app, [QUERY, "--json"]).stdout)

    with (
        patch.object(
            tools_module, "svc_search", return_value=json.loads(json.dumps(RAW_WEAK))
        ),
        patch.object(
            tools_module,
            "svc_status",
            return_value=[
                mcp_status("wiki", number_of_documents=None),
                mcp_status("code", number_of_documents=None),
            ],
        ),
        patch.object(server_module, "_get_config", return_value=_mock_search_config()),
    ):
        ctx = scoped("wiki", "code")
        mcp = run_async(_mcp_search_tool().fn(QUERY, ctx=ctx))

    assert cli == mcp
