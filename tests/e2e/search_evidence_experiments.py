"""Pack and measure candidate-only arms over the frozen installed corpus."""

from __future__ import annotations

import json
from copy import deepcopy
from collections.abc import Mapping
from time import perf_counter
from typing import Any

from indexed.eval.evidence_capture import load_wire_tokenizer
from indexed.protocols.reference import decode_reference, reference_for_chunk

from search_evidence_workflow import (
    CAP_BYTES,
    COLLECTIONS,
    Requests,
    citation_signature,
    citations,
    scope_states,
    verify_expansion,
    write,
)


def compact(result: dict[str, Any]) -> str:
    return json.dumps(
        result, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def ordered_documents(result: Mapping[str, Any]) -> list[tuple[str, str]]:
    return [(row["collection"], row["id"]) for row in result["documents"]]


def replay_frame(
    original: dict[str, Any],
    support: dict[tuple[str, str], list[dict[str, Any]]],
    mode: str,
) -> dict[str, Any]:
    """Keep ordered lead anchors constant and allocate whole support under one cap."""
    result = deepcopy(original)
    budget = result["evidence"]
    requested = sum(map(len, support.values()))
    budget.update(
        mode=mode,
        admitted_hits=len(result["documents"]),
        omitted_hits=0,
        admitted_passages=0,
        omitted_passages=requested,
    )
    result["counts"]["hits"] = len(result["documents"])
    for document in result["documents"]:
        document["hits"] = document["hits"][:1]
        document.pop("supporting_passages", None)
    for source in result["sources"]:
        if "hits" in source:
            source["hits"] = sum(
                document["collection"] == source["collection"]
                for document in result["documents"]
            )
    budget["status"] = (
        "truncated" if requested or budget["omitted_hits"] else "complete"
    )
    assert len(compact(result).encode()) <= CAP_BYTES, (
        "The common lead anchors exceed the replay budget"
    )
    # Add a whole passage per document in rank order before adding second support.
    for index in range(max(map(len, support.values()), default=0)):
        for document in result["documents"]:
            key = document["collection"], document["id"]
            candidates = support.get(key, [])
            if index >= len(candidates):
                continue
            passages = document.setdefault("supporting_passages", [])
            passages.append(candidates[index])
            budget["admitted_passages"] += 1
            budget["omitted_passages"] -= 1
            budget["status"] = (
                "truncated"
                if budget["omitted_hits"] or budget["omitted_passages"]
                else "complete"
            )
            if len(compact(result).encode()) > CAP_BYTES:
                passages.pop()
                if not passages:
                    del document["supporting_passages"]
                budget["admitted_passages"] -= 1
                budget["omitted_passages"] += 1
                budget["status"] = "truncated"
    return result


async def neighbor_passage(
    requests: Requests,
    document: dict[str, Any],
    known: dict[tuple[str, str, int], dict[str, Any]],
) -> dict[str, Any] | None:
    lead = document["hits"][0]
    ref = lead.get("ref")
    if not ref:
        return None
    if ref not in requests.neighbors:
        requests.neighbors[ref] = await requests.call(
            "expand", reference=ref, before=1, after=1, max_chunks=3
        )
    window = requests.neighbors[ref]
    verify_expansion(window, document, lead)
    context = {
        chunk["role"]: chunk for chunk in window["chunks"] if chunk["role"] != "match"
    }
    neighbor = context.get("after", context.get("before"))
    if neighbor is None:
        return None
    key = document["collection"], document["id"], neighbor["chunk"]
    if sibling := known.get(key):
        return {
            key: sibling[key]
            for key in ("chunk", "ref", "text", "locator", "url")
            if key in sibling
        } | {
            "reason": "neighbor",
        }
    generation = decode_reference(ref).generation
    raw = neighbor["text"]
    if neighbor["locator"]["kind"] == "line_span":
        raw = f"# {neighbor['locator']['path']}\n{raw}"
    sibling_ref = reference_for_chunk(*key, raw, generation=generation)
    if not sibling_ref:
        return None
    reopened = await requests.call("expand", reference=sibling_ref, before=0, after=0)
    if reopened.get("schema") != "indexed.expand/1":
        return None
    passage = {
        "chunk": neighbor["chunk"],
        "locator": neighbor["locator"],
        "text": neighbor["text"],
        "ref": sibling_ref,
        "reason": "neighbor",
    }
    verify_expansion(reopened, document, passage)
    requests.expansions[sibling_ref] = reopened
    return passage


async def degraded_source(requests: Requests, query: str) -> dict[str, Any]:
    definition = requests.work.workspace / "indexed.toml"
    before = definition.read_text(encoding="utf-8")
    definition.write_text(
        before.replace('"quarry-issues"]', '"quarry-issues", "quarry-unbuilt"]'),
        encoding="utf-8",
    )
    try:
        result = await requests.call(
            "search",
            query=query,
            evidence_mode="targeted",
            max_response_bytes=CAP_BYTES,
        )
    finally:
        definition.write_text(before, encoding="utf-8")
    assert scope_states(result) == {
        **dict.fromkeys(COLLECTIONS, "ok"),
        "quarry-unbuilt": "missing",
    }, result
    await requests.verify_results(result)
    return result


def measurement(
    result: dict[str, Any], elapsed: float, tokenizer: Any
) -> dict[str, Any]:
    wire = compact(result)
    return {
        "seconds": elapsed,
        "wire_bytes": len(wire.encode("utf-8")),
        "tokens": len(tokenizer.encode(wire, add_special_tokens=False).ids),
    }


async def candidate_experiments(
    requests: Requests,
    cases: dict[str, Any],
    common: list[dict[str, Any]],
    tokenizer_path: str,
) -> dict[str, Any]:
    tokenizer = load_wire_tokenizer(tokenizer_path)
    known = {
        (doc["collection"], doc["id"], hit["chunk"]): hit
        for row in common
        for doc, hit in citations(row["mcp"])
    }
    options = {
        "ranking-hybrid": (False, False),
        "ranking-exact": (True, False),
        "ranking-neural": (False, True),
        "ranking-both": (True, True),
    }
    arms: dict[str, list[Any]] = {
        name: []
        for name in (
            *options,
            "product-targeted",
            "passage-lead",
            "passage-neighbor",
            "passage-targeted",
        )
    }
    reference_results = []
    manifest = json.loads((requests.work.fixture / "corpus.json").read_bytes())
    expected_ids = {
        (row["collection"], row["document_id"]) for row in manifest["files"]
    }
    cli_parity = None
    limited = None
    named_targeted = None
    target_query = None
    for index, case in enumerate(cases["cases"]):
        query = case["query"]
        case_id = case["id"]
        pool = await requests.call(
            "search",
            query=query,
            min_relevance=0.0,
            prerank=False,
            rerank=False,
            evidence_mode="lead",
            max_response_bytes=CAP_BYTES,
        )
        ordered_ids = ordered_documents(pool)
        reference_results.append(
            {
                "case_id": case_id,
                "ordered_documents": ordered_ids,
                "missing_fixture_documents": sorted(expected_ids - set(ordered_ids)),
                "floor": 0,
            }
        )
        arm_names = list(options)
        by_name = {}
        for name in arm_names[index % 4 :] + arm_names[: index % 4]:
            prerank, rerank = options[name]
            result = await requests.call(
                "search",
                query=query,
                prerank=prerank,
                rerank=rerank,
                evidence_mode="lead",
                max_response_bytes=CAP_BYTES,
            )
            elapsed = requests.work.timings[-1]["seconds"]
            assert scope_states(result) == dict.fromkeys(COLLECTIONS, "ok"), result
            assert set(ordered_documents(result)) <= set(ordered_documents(pool)), (
                name,
                result,
            )
            assert result["min_relevance"] == cases["abstention_floor"], result
            assert result["evidence"]["max_response_bytes"] == CAP_BYTES, result
            if prerank or rerank:
                assert {stage["collection"] for stage in result["ranking"]} == set(
                    COLLECTIONS
                )
            await requests.verify_results(result)
            metrics = measurement(result, elapsed, tokenizer)
            assert metrics["wire_bytes"] <= CAP_BYTES, metrics
            by_name[name] = result, elapsed
            stages = result.get("ranking", [])
            metrics["neural_shortlist_candidates"] = sum(
                stage["rerank"].get("candidates", 0) for stage in stages
            )
            metrics["successful_cross_encoder_pairs"] = sum(
                stage["rerank"].get("candidates", 0)
                for stage in stages
                if stage["rerank"]["applied"]
            )
            arms[name].append(
                {
                    "case_id": case_id,
                    "result": result,
                    "metrics": metrics,
                    "requested": {"prerank": prerank, "rerank": rerank},
                }
            )
        raw_lead, lead_elapsed = by_name["ranking-hybrid"]
        raw_targeted = await requests.call(
            "search",
            query=query,
            evidence_mode="targeted",
            max_response_bytes=CAP_BYTES,
            prerank=False,
            rerank=False,
        )
        targeted_elapsed = requests.work.timings[-1]["seconds"]
        assert ordered_documents(raw_lead) == ordered_documents(raw_targeted), (
            raw_lead,
            raw_targeted,
        )
        assert [doc["hits"][0] for doc in raw_lead["documents"]] == [
            doc["hits"][0] for doc in raw_targeted["documents"]
        ]
        await requests.verify_results(raw_targeted)
        raw_metrics = measurement(raw_targeted, targeted_elapsed, tokenizer)
        assert raw_metrics["wire_bytes"] <= CAP_BYTES, raw_metrics
        arms["product-targeted"].append(
            {"case_id": case_id, "result": raw_targeted, "metrics": raw_metrics}
        )
        targeted = {
            (doc["collection"], doc["id"]): doc.get("supporting_passages", [])
            for doc in raw_targeted["documents"]
        }
        started = perf_counter()
        neighbors = {}
        for doc in raw_lead["documents"]:
            if neighbor := await neighbor_passage(requests, doc, known):
                neighbors[(doc["collection"], doc["id"])] = [neighbor]
        neighbor_elapsed = lead_elapsed + perf_counter() - started
        replay = (
            ("passage-lead", "lead", {}, lead_elapsed),
            ("passage-neighbor", "targeted", neighbors, neighbor_elapsed),
            ("passage-targeted", "targeted", targeted, targeted_elapsed),
        )
        for name, mode, support, elapsed in replay:
            started = perf_counter()
            result = replay_frame(raw_lead, support, mode)
            elapsed += perf_counter() - started
            await requests.verify_results(result)
            arms[name].append(
                {
                    "case_id": case_id,
                    "result": result,
                    "metrics": measurement(result, elapsed, tokenizer),
                }
            )
        if case_id == "request-scope-investigation":
            target_query = query
            cli = requests.work.search(
                query,
                "--evidence-mode",
                "targeted",
                "--max-response-bytes",
                str(CAP_BYTES),
                "--no-prerank",
                "--no-rerank",
            )
            assert citation_signature(cli) == citation_signature(raw_targeted), (
                cli,
                raw_targeted,
            )
            cli_parity = {"cli": cli, "mcp": raw_targeted, "metrics": raw_metrics}
            named_targeted = await requests.call(
                "search_collection",
                collection="quarry-issues",
                query=query,
                evidence_mode="targeted",
                max_response_bytes=CAP_BYTES,
            )
            assert scope_states(named_targeted) == {"quarry-issues": "ok"}, (
                named_targeted
            )
            assert named_targeted["evidence"]["mode"] == "targeted", named_targeted
            await requests.verify_results(named_targeted)
            limited = await requests.call(
                "search", query=query, evidence_mode="targeted", max_response_bytes=1
            )
            assert limited["evidence"]["status"] == "metadata_exceeds_budget", limited

        output = requests.work.directory / "experiments" / f"{case_id}.json"
        output.parent.mkdir(exist_ok=True)
        write(
            output,
            {
                "unfloored_reference": reference_results[-1],
                **{name: rows[-1] for name, rows in arms.items()},
            },
        )

    assert cli_parity is not None and target_query is not None
    assert any(
        row["result"]["evidence"]["admitted_passages"]
        for row in arms["passage-targeted"]
    )
    return {
        "status": "captured",
        "classification": "candidate-only",
        "max_response_bytes": CAP_BYTES,
        "arms": arms,
        "unfloored_reference_results": reference_results,
        "reference_result_note": "Unfloored delivered documents from unmodified hybrid search. Retrieval stage counts are recorded with each product ranking response.",
        "matching_checkout_cli_mcp": cli_parity,
        "targeted_search_collection": named_targeted,
        "metadata_exceeds_budget": limited,
        "degraded": await degraded_source(requests, target_query),
        "exact_injection": {
            "status": "not-requested",
            "note": "The exact arm only promotes in-pool candidates.",
        },
        "wider_shortlist": {
            "status": "not-applicable",
            "note": "The corpus has eight documents, within the production shortlist cap.",
        },
    }
