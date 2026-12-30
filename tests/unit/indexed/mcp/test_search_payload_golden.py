"""Golden-output test for the ONE documented search shape (`indexed.search/1`).

Three surfaces must emit byte-identical payloads from one builder:

1. ``indexed.mcp.formatting.build_search_payload`` — the builder itself;
2. the MCP tools ``search`` / ``search_collection`` — what an agent receives;
3. ``indexed search --json`` (and its legacy alias ``--simple-output``) — what
   a shell, a script or an agent's Bash tool receives.

The expected payload is HAND-WRITTEN in ``golden/search_payload.json``, not
generated from the implementation: it is the contract, so a behaviour change
has to disagree with a file a human wrote (issues #108/#109).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from typer.testing import CliRunner

import indexed.mcp.server as server_module
import indexed.mcp.tools as tools_module
from indexed.cli.knowledge.commands import search as search_cmd
from indexed.core.facade_config import CoreV2SearchConfig
from indexed.mcp.formatting import build_search_payload

pytestmark = pytest.mark.unit

GOLDEN = Path(__file__).parent / "golden" / "search_payload.json"
QUERY = "how is relevance unified across engines"

#: The raw core result the golden payload is built from: one v1 collection
#: (squared-L2, code + Markdown chunks) and one v2 collection (cosine, Outline
#: document). Between them they cover every locator kind the shape emits
#: except ``document``, which has its own unit test in ``test_formatting``.
RAW_RESULTS: dict[str, Any] = {
    "indexed-src": {
        "collectionName": "indexed-src",
        "indexerName": "e5-small",
        "sourceType": "localFiles",
        "results": [
            {
                "id": "src/indexed/utils/relevance.py",
                "url": "file:///repo/src/indexed/utils/relevance.py",
                "matchedChunks": [
                    {
                        "chunkNumber": 1,
                        "score": 0.75,
                        "content": {
                            "indexedData": 'HIGHER_IS_BETTER = frozenset({"cosine", "rerank"})',
                            "metadata": {
                                "language": "python",
                                "node_type": "module",
                                "start_line": 17,
                                "end_line": 18,
                                "file_path": "/repo/src/indexed/utils/relevance.py",
                            },
                        },
                    },
                    {
                        "chunkNumber": 2,
                        "score": 0.25,
                        "content": {
                            "indexedData": (
                                "# /repo/src/indexed/utils/relevance.py\n"
                                "def unified_relevance(raw_score, score_kind):\n"
                                "    return 1.0\n"
                            ),
                            "metadata": {
                                "language": "python",
                                "node_type": "function_definition",
                                "start_line": 20,
                                "end_line": 38,
                                "file_path": "/repo/src/indexed/utils/relevance.py",
                            },
                        },
                    },
                ],
            },
            {
                "id": "docs/search.md",
                "url": "file:///repo/docs/search.md",
                "matchedChunks": [
                    {
                        "chunkNumber": 2,
                        "score": 1.5,
                        "content": {
                            "indexedData": (
                                "## Output shape\n\n"
                                "Agents get one payload, documents grouped."
                            ),
                            "metadata": {"headings": ["Search", "Output shape"]},
                        },
                    }
                ],
            },
        ],
    },
    "notes-v2": {
        "collectionName": "notes-v2",
        "indexerName": "bge-m3",
        "sourceType": "outline",
        "scoreKind": "cosine",
        "results": [
            {
                "id": "page-42",
                "url": "https://outline.example/page-42",
                "matchedChunks": [
                    {
                        "chunkNumber": 3,
                        "score": 0.91,
                        "content": {
                            "indexedData": (
                                "Reranking replaces the cosine score with a "
                                "cross-encoder logit."
                            ),
                            "metadata": {
                                "headings": ["Rerank", "Cross-engine relevance"],
                                "src_meta": {"sourceId": "page-42"},
                            },
                        },
                    }
                ],
            }
        ],
    },
}


def _golden() -> dict:
    return json.loads(GOLDEN.read_text())


def test_builder_matches_the_golden_payload() -> None:
    """The builder's output must equal the hand-written golden file exactly —
    including key order, so the documented shape cannot drift silently."""
    sources = [
        {"collection": name, "refreshed_at": "2026-11-26T09:00:00+00:00"}
        for name in RAW_RESULTS
    ]
    payload = build_search_payload(RAW_RESULTS, QUERY, sources=sources)

    assert payload == _golden()
    assert json.dumps(payload, indent=2) + "\n" == GOLDEN.read_text()


# --- surface 2: the MCP tool -------------------------------------------------


def _mcp_search_tool():
    return asyncio.run(server_module.mcp.get_tool("search"))


def run_async(coro_or_result):
    """Run coroutine synchronously or return result directly if not a coroutine."""
    if asyncio.iscoroutine(coro_or_result):
        return asyncio.run(coro_or_result)
    return coro_or_result


@pytest.mark.parametrize("include_matched_chunks", [True, False])
def test_mcp_search_tool_returns_the_golden_payload(
    include_matched_chunks, scoped: Any, mcp_status: Any
) -> None:
    search_cfg = MagicMock()
    search_cfg.max_docs = 10
    search_cfg.max_chunks = 30
    search_cfg.score_threshold = None
    search_cfg.min_relevance = 0.0
    search_cfg.include_full_text = False
    search_cfg.include_all_chunks = False
    search_cfg.include_matched_chunks = include_matched_chunks

    def search_service(query, **kwargs):
        raw = json.loads(json.dumps(RAW_RESULTS))
        if not kwargs["include_matched_chunks"]:
            for collection in raw.values():
                for document in collection["results"]:
                    for chunk in document["matchedChunks"]:
                        chunk.pop("content")
        return raw

    with (
        patch.object(tools_module, "svc_search", side_effect=search_service),
        patch.object(
            tools_module,
            "svc_status",
            return_value=[
                mcp_status("indexed-src", number_of_documents=None),
                mcp_status("notes-v2", source_type="outline", number_of_documents=None),
            ],
        ),
        patch.object(server_module, "_get_config", return_value=search_cfg),
    ):
        # The golden payload's two collections are the request's selection, so
        # the tool searches exactly them from the roots' definition (#345).
        ctx = scoped("indexed-src", "notes-v2")
        payload = run_async(_mcp_search_tool().fn(QUERY, ctx=ctx))

    assert payload == _golden()


# --- surface 3: the CLI ------------------------------------------------------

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


def _patch_search_command(monkeypatch) -> None:
    statuses = []
    for name in RAW_RESULTS:
        status = Mock()
        status.name = name
        status.indexers = ["default"]
        # The same age the MCP status fixture states, so both surfaces agree.
        status.updated_time = "2026-11-26T09:00:00+00:00"
        # The reader type the store reports; the payload must state it without
        # inventing anything (#340).
        status.source_type = RAW_RESULTS[name]["sourceType"]
        statuses.append(status)

    def fake_svc_search(query, configs, **_kwargs):
        return RAW_RESULTS

    monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: statuses)
    monkeypatch.setattr(search_cmd, "svc_search", fake_svc_search)
    monkeypatch.setattr(search_cmd, "setup_root_logger", lambda **kw: None)
    monkeypatch.setattr(search_cmd, "is_verbose_mode", lambda: False)
    monkeypatch.setattr(search_cmd, "SourceConfig", lambda **kw: Mock())
    # This golden pins the payload SHAPE with the relevance floor off; the
    # floor and its abstention marker have their own suite
    # (test_search_abstention.py), so a weak fixture hit is not pruned here.
    golden_cfg = CoreV2SearchConfig()
    golden_cfg.min_relevance = 0.0
    monkeypatch.setattr(search_cmd, "_load_search_config", lambda: golden_cfg)


def test_cli_json_flag_emits_the_golden_payload(monkeypatch) -> None:
    _patch_search_command(monkeypatch)

    result = runner.invoke(search_cmd.app, [QUERY, "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == _golden()


def test_cli_simple_output_alias_emits_the_same_payload(monkeypatch) -> None:
    """``--simple-output`` is the legacy alias of ``--json``; one shape, not two."""
    from indexed.cli.utils.simple_output import reset_simple_output, set_simple_output

    _patch_search_command(monkeypatch)
    set_simple_output(True)
    try:
        result = runner.invoke(search_cmd.app, [QUERY])
    finally:
        reset_simple_output()

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == _golden()


def test_cli_json_stdout_is_parseable_with_no_human_chrome(monkeypatch) -> None:
    """Nothing an agent must strip: stdout is the JSON document and nothing else."""
    _patch_search_command(monkeypatch)

    result = runner.invoke(search_cmd.app, [QUERY, "--json"])

    assert result.stdout.strip().startswith("{")
    assert result.stdout.rstrip().endswith("}")
    assert "indexed.search/1" in result.stdout


# --- surface 4: the failure envelope -----------------------------------------
#
# A failed request is NOT the success payload with empty lists — a consumer must
# be able to tell the two apart without guessing. Both surfaces document their
# failure body (``docs/spec/tech/app/app-search-result-contract.md``): the CLI prints
# ``{"error": str}`` and exits non-zero; MCP returns ``{"error": str, "type": str}``
# so an agent can branch on the class (e.g. ``MCPError``) rather than the prose.


def test_cli_json_failure_is_an_error_envelope_and_a_nonzero_exit(monkeypatch) -> None:
    _patch_search_command(monkeypatch)
    monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [])

    result = runner.invoke(search_cmd.app, [QUERY, "--json", "-c", "no-such"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert list(payload) == ["error"]
    assert "no-such" in payload["error"]


def test_cli_json_empty_store_reports_an_error_body_but_exits_zero(monkeypatch) -> None:
    """An empty store is not a failed request: the body says why there is nothing
    (`error`, no `schema`) and the exit code stays 0 — that pair is the documented
    contract, so a consumer reads `schema`/`error` rather than a status code."""
    _patch_search_command(monkeypatch)
    monkeypatch.setattr(search_cmd, "status", lambda *a, **kw: [])

    result = runner.invoke(search_cmd.app, [QUERY, "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload == {"error": "No collections found"}


def test_mcp_search_failure_is_an_error_envelope_with_a_type(
    scoped: Any, mcp_status: Any
) -> None:
    from indexed.cli.errors import MCPError

    search_cfg = MagicMock()
    search_cfg.max_docs = 10
    search_cfg.max_chunks = 30
    search_cfg.score_threshold = None
    search_cfg.include_full_text = False
    search_cfg.include_all_chunks = False
    search_cfg.include_matched_chunks = True

    with (
        patch.object(
            tools_module, "svc_search", side_effect=MCPError("collection exploded")
        ),
        patch.object(tools_module, "svc_status", return_value=[mcp_status("col")]),
        patch.object(server_module, "_get_config", return_value=search_cfg),
    ):
        payload = run_async(_mcp_search_tool().fn(QUERY, ctx=scoped("col")))

    assert list(payload) == ["error", "type"]
    assert payload == {"error": "collection exploded", "type": "MCPError"}


def _search_config() -> MagicMock:
    search_cfg = MagicMock()
    search_cfg.max_docs = 10
    search_cfg.max_chunks = 30
    search_cfg.score_threshold = None
    search_cfg.include_full_text = False
    search_cfg.include_all_chunks = False
    search_cfg.include_matched_chunks = True
    return search_cfg


def test_mcp_empty_store_is_the_success_shape_with_no_collections(
    scoped: Any, mcp_status: Any
) -> None:
    """An empty store is NOT an error envelope on MCP (the CLI reports one): the
    tool returns the success payload with `collections: []`, which is how a
    consumer tells "nothing was searched" from "searched, nothing matched"
    (docs/spec/tech/app/app-search-result-bodies.md).

    The selected name still appears in ``sources`` — with #340 a scope never
    shrinks to silence — carrying the store's verdict on it."""
    with (
        patch.object(tools_module, "svc_search", return_value={}),
        patch.object(tools_module, "svc_status", return_value=[]),
        patch.object(server_module, "_get_config", return_value=_search_config()),
    ):
        payload = run_async(_mcp_search_tool().fn(QUERY, ctx=scoped("col")))

    assert "error" not in payload
    assert payload["schema"] == "indexed.search/1"
    assert payload["counts"] == {"documents": 0, "hits": 0}
    assert payload["collections"] == []
    assert payload["documents"] == []
    assert [source["collection"] for source in payload["sources"]] == ["col"]
    assert payload["sources"][0]["status"] == "unusable"
    assert payload["sources"][0]["error"]


def test_mcp_search_collection_unknown_is_a_bare_error_body(
    scoped: Any,
) -> None:
    """`search_collection` answers an unknown name with `{"error"}` and no `type`
    — the other MCP failure body. Pinned so the documented asymmetry cannot drift
    back into a single lookalike envelope (collection_errors.py)."""
    tool = asyncio.run(server_module.mcp.get_tool("search_collection"))

    with (
        patch.object(tools_module, "svc_status", return_value=[]),
        patch(
            "indexed.mcp.collection_errors.svc_collection_exists", return_value=False
        ),
        patch.object(server_module, "_get_config", return_value=_search_config()),
    ):
        # ``ghost`` is in the request's selection, so the answer is the store's
        # (unknown name), not the scope refusing it (#345).
        payload = run_async(tool.fn("ghost", QUERY, ctx=scoped("ghost")))

    assert payload == {"error": "Collection 'ghost' not found or has no indexers"}


def test_targeted_budget_counts_utf8_and_never_orphans_passages() -> None:
    from copy import deepcopy

    raw = deepcopy(RAW_RESULTS)
    doc = raw["indexed-src"]["results"][0]
    support = {
        "chunkNumber": 4,
        "content": {
            "indexedData": 'résumé 文 "quoted"\n\\next',
            "metadata": {"headings": ["文", "Supporting section"]},
        },
        "reason": "query_terms",
    }
    doc["supportingPassages"] = [support]
    generation = "a" * 32
    raw["indexed-src"]["generation"] = generation

    def run(cap: int) -> dict:
        return build_search_payload(
            raw, QUERY, evidence_mode="targeted", max_response_bytes=cap
        )

    def size(payload: dict) -> int:
        return len(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        )

    full = run(5_000)
    first = next(doc for doc in full["documents"] if doc["collection"] == "indexed-src")
    assert first["supporting_passages"][0]["text"] == support["content"]["indexedData"]
    from indexed.protocols.reference import decode_reference

    assert (
        decode_reference(first["supporting_passages"][0]["ref"]).generation
        == generation
    )
    over = run(1)
    assert over["evidence"]["status"] == "metadata_exceeds_budget"
    assert over["documents"] == []
    assert [row["status"] for row in over["sources"]] == ["ok", "ok"]
    for cap in (250, 500, 800, 1_000, 1_500):
        payload = run(cap)
        if payload["evidence"]["status"] != "metadata_exceeds_budget":
            assert size(payload) <= cap
        assert all(doc["hits"] for doc in payload["documents"])
        assert payload["counts"]["documents"] == len(payload["documents"])


def test_targeted_payload_is_shared_by_cli_and_mcp(
    monkeypatch, scoped, mcp_status
) -> None:
    import asyncio
    from copy import deepcopy

    raw = deepcopy(RAW_RESULTS)
    doc = raw["indexed-src"]["results"][0]
    doc["supportingPassages"] = [
        {
            "chunkNumber": 7,
            "content": {"indexedData": 'résumé 文 "quoted"\n\\next', "metadata": {}},
            "reason": "neighbor",
        },
    ]
    _patch_search_command(monkeypatch)

    def search_service(query, **kwargs):
        assert kwargs["evidence_mode"] == "targeted"
        assert kwargs["min_relevance"] == 0.25
        assert kwargs["prerank"] is False
        assert kwargs["rerank"] is False
        return (
            raw if len(kwargs["configs"]) > 1 else {"indexed-src": raw["indexed-src"]}
        )

    monkeypatch.setattr(search_cmd, "svc_search", search_service)
    cli = runner.invoke(
        search_cmd.app,
        [
            QUERY,
            "--json",
            "--evidence-mode",
            "targeted",
            "--max-response-bytes",
            "5000",
            "--min-relevance",
            "0.25",
            "--no-prerank",
            "--no-rerank",
        ],
    )
    assert cli.exit_code == 0, cli.output
    human = runner.invoke(
        search_cmd.app,
        [
            QUERY,
            "--evidence-mode",
            "targeted",
            "--min-relevance",
            "0.25",
            "--no-prerank",
            "--no-rerank",
        ],
    )
    assert human.exit_code == 0, human.output
    assert "Supporting passage 7" in human.output

    with (
        patch.object(tools_module, "svc_search", side_effect=search_service),
        patch.object(
            tools_module,
            "svc_status",
            return_value=[
                mcp_status("indexed-src", number_of_documents=None),
                mcp_status("notes-v2", source_type="outline", number_of_documents=None),
            ],
        ),
        patch.object(
            server_module,
            "_get_config",
            return_value=CoreV2SearchConfig(min_relevance=0),
        ),
    ):
        ctx = scoped("indexed-src", "notes-v2")
        opts = {
            "evidence_mode": "targeted",
            "max_response_bytes": 5_000,
            "min_relevance": 0.25,
            "prerank": False,
            "rerank": False,
            "ctx": ctx,
        }
        mcp = run_async(_mcp_search_tool().fn(QUERY, **opts))
        tool = asyncio.run(server_module.mcp.get_tool("search_collection"))
        assert tool is not None
        collection = run_async(tool.fn("indexed-src", QUERY, **opts))
    assert json.loads(cli.stdout) == mcp
    assert len(cli.stdout.rstrip("\n").encode()) <= 5_000
    assert (
        collection["documents"][0]["supporting_passages"][0]["text"]
        == doc["supportingPassages"][0]["content"]["indexedData"]
    )


def test_budget_admits_support_in_document_rounds_at_the_exact_byte_limit() -> None:
    from copy import deepcopy

    def chunk(number: int, text: str):
        return {"chunkNumber": number, "content": {"indexedData": text}}

    raw = {
        "demo": {
            "scoreKind": "cosine",
            "results": [
                {
                    "id": name,
                    "matchedChunks": [{**chunk(0, "lead content"), "score": 0.8}],
                    "supportingPassages": [
                        {**chunk(1, '文 "support one"\\'), "reason": "neighbor"},
                        {**chunk(2, '文 "support two"\\'), "reason": "neighbor"},
                    ],
                }
                for name in ("first", "other")
            ],
        }
    }

    def run(cap: int):
        return build_search_payload(
            raw, "文", evidence_mode="targeted", max_response_bytes=cap
        )

    def body_size(payload: dict) -> int:
        return len(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        )

    expect = deepcopy(run(5000))
    for doc in expect["documents"]:
        doc["supporting_passages"].pop()
    expect["evidence"].update(
        status="truncated", admitted_passages=2, omitted_passages=2
    )
    expect["evidence"]["max_response_bytes"] = body_size(expect)
    cap = body_size(expect)
    expect["evidence"]["max_response_bytes"] = cap
    payload = run(cap)
    assert payload == expect
    assert body_size(payload) == cap
    tight = run(cap - 1)
    assert body_size(tight) <= cap - 1
    assert "supporting_passages" not in tight["documents"][1]
