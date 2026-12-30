"""Opt-in ranking and supporting passage selection over already loaded nodes."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from loguru import logger

from indexed.core.result_identity import is_identity_text
from indexed.protocols.results import PassageReason, RankingStage
from indexed.utils.provenance import build_locator, embedding_text

if TYPE_CHECKING:
    from llama_index.core.schema import NodeWithScore

    from indexed.core.v2.config_models import CoreV2RerankConfig

RERANK_CANDIDATES = 8
_MAX_PASSAGES = 2
_PATH = re.compile(r"/?(?:[\w.@~+ -]+/)*[\w.@~+ -]+\.[\w+-]+")
_GITHUB_ISSUE = re.compile(r"[\w.-]+/[\w.-]+#[0-9]+")
_JIRA_ISSUE = re.compile(r"[A-Z][A-Z0-9]+-[0-9]+", re.IGNORECASE)
_DEFINITION_QUERY = re.compile(
    r"\b(?:definition\s+of|def|function|class|symbol)\s+`?([A-Za-z_]\w*)"
    r"|`([A-Za-z_]\w*)`"
    r"|(?<![\w.])([A-Za-z_]\w*)\s+(?:is\s+)?defined\b",
    re.IGNORECASE,
)
_DEFINITION = re.compile(
    r"^\s*(?:(?:pub|export|async|unsafe)\s+)*(?:def|class|fn|func|function|struct|"
    r"interface|enum|trait|type)\s+([A-Za-z_]\w*)",
    re.MULTILINE,
)


def source_id(node: Any) -> str:
    return str((node.metadata or {}).get("source_id") or node.node_id)


def exact_candidates(
    query: str, pool: Sequence[NodeWithScore], source_type: str
) -> dict[str, NodeWithScore]:
    """Return one in-pool witness per explicitly named, scoped document."""
    tokens = {word.strip("`'\",.;:!?()[]{}<>") for word in query.split()}
    quoted_paths = set(re.findall(r"[`\"]([^`\"\n]+)[`\"]", query))
    paths = {
        token.removeprefix("./")
        for token in tokens | quoted_paths
        if _PATH.fullmatch(token.removeprefix("./"))
    }
    issues = {
        token.casefold()
        for token in tokens
        if _GITHUB_ISSUE.fullmatch(token) or _JIRA_ISSUE.fullmatch(token)
    }
    definitions = {
        name for match in _DEFINITION_QUERY.findall(query) for name in match if name
    }
    witnesses: dict[str, NodeWithScore] = {}
    for candidate in pool:
        node = candidate.node
        key = source_id(node)
        if key in witnesses:
            continue
        if source_type in {"github", "jira"} and key.casefold() in issues:
            witnesses[key] = candidate
        elif source_type in {"files", "localFiles"}:
            meta = node.metadata or {}
            url = meta.get("url")
            path = (
                build_locator(meta, url if isinstance(url, str) else "").get("path")
                if paths
                else None
            )
            named_path = key in paths or (isinstance(path, str) and path in paths)
            if named_path or (
                definitions
                and "start_line" in meta
                and definitions.intersection(_DEFINITION.findall(node.get_content()))
            ):
                witnesses[key] = candidate
    return witnesses


def rerank_shortlist(
    query: str,
    pools: dict[str, list[NodeWithScore]],
    promoted: dict[str, dict[str, NodeWithScore]],
    config: CoreV2RerankConfig,
    score: Callable[
        [list[NodeWithScore], str, CoreV2RerankConfig], list[NodeWithScore]
    ],
) -> tuple[dict[str, list[NodeWithScore]], dict[str, RankingStage]]:
    """Score one representative per document and keep the base pool on failure."""
    ranked = [
        (name, node, source_id(node.node))
        for name, pool in pools.items()
        for node in pool
    ]
    ranked.sort(
        key=lambda item: (
            promoted[item[0]].get(item[2]) is not item[1],
            -float(item[1].score or 0.0),
        )
    )
    shortlist = []
    observed: set[tuple[str, str]] = set()
    for name, node, doc_id in ranked:
        key = (name, doc_id)
        if key not in observed:
            observed.add(key)
            shortlist.append((name, node, doc_id))
            if len(shortlist) == RERANK_CANDIDATES:
                break

    attempted: dict[str, list[str]] = {name: [] for name in pools}
    by_identity = {}
    for index, (name, node, doc_id) in enumerate(shortlist):
        by_identity[id(node.node)] = (index, name)
        attempted[name].append(doc_id)

    unavailable: dict[str, RankingStage] = {
        name: {
            "applied": False,
            "reason": "outside_shortlist" if pools[name] else "no_candidates",
            "candidates": len(doc_ids),
        }
        for name, doc_ids in attempted.items()
    }
    if not shortlist:
        return {}, unavailable

    # A model postprocessor may mutate scores before failing. Keep base nodes untouched.
    inputs = [node.model_copy() for _, node, _ in shortlist]
    # Keep top_n a per-collection delivery limit when the shortlist spans sources.
    model_config = (
        config
        if len({name for name, _, _ in shortlist}) == 1
        else config.model_copy(update={"top_n": len(shortlist)})
    )
    try:
        scored = score(inputs, query, model_config)
    except Exception as exc:
        logger.debug("Cross-encoder rerank unavailable: {}", exc)
        return {}, {
            name: RankingStage(applied=False, reason="unavailable", candidates=len(ids))
            if ids
            else unavailable[name]
            for name, ids in attempted.items()
        }

    identities = [id(node.node) for node in scored]
    if (
        len(scored) < min(len(shortlist), model_config.top_n)
        or len(scored) > len(shortlist)
        or len(set(identities)) != len(identities)
        or any(identity not in by_identity for identity in identities)
        or any(node.score is None or not math.isfinite(node.score) for node in scored)
    ):
        return {}, {
            name: RankingStage(
                applied=False, reason="unusable_scores", candidates=len(ids)
            )
            if ids
            else unavailable[name]
            for name, ids in attempted.items()
        }

    # The model's sort is implementation-specific; use base ranks for ties.
    scored.sort(
        key=lambda node: (-float(node.score or 0.0), by_identity[id(node.node)][0])
    )
    output: dict[str, list[NodeWithScore]] = {
        name: [] for name, doc_ids in attempted.items() if doc_ids
    }
    for node in scored:
        _, name = by_identity[id(node.node)]
        if len(output[name]) < config.top_n:
            output[name].append(node)
    return output, {
        name: RankingStage(applied=True, candidates=len(ids), documents=ids)
        if ids
        else unavailable[name]
        for name, ids in attempted.items()
    }


def select_passages(
    query: str, document: dict[str, Any], chunks: list[Any]
) -> list[dict[str, Any]]:
    """Pick whole stored chunks from one admitted document's loaded snapshot."""
    from indexed.core.v2.lexical import tokenize

    matches = {chunk["chunkNumber"] for chunk in document["matchedChunks"]}
    terms = set(tokenize(query))
    anchors = [
        node for node in chunks if (node.metadata or {}).get("chunk_number") in matches
    ]
    ranked: list[tuple[int, bool, int, int, Any, PassageReason]] = []
    for node in chunks:
        metadata = node.metadata or {}
        index = metadata.get("chunk_number")
        if not isinstance(index, int) or index in matches:
            continue
        text = node.get_content()
        if not text.strip() or is_identity_text(
            text,
            document_id=document["id"],
            path=document.get("path"),
            url=document.get("url"),
        ):
            continue
        lexical = len(terms.intersection(tokenize(embedding_text(text, metadata))))
        hops = min(
            (abs(index - anchor.metadata["chunk_number"]) for anchor in anchors),
            default=2,
        )
        same_section = any(
            metadata.get(key) and metadata[key] == anchor.metadata.get(key)
            for key in ("headings", "page", "commentUrl")
            for anchor in anchors
        )
        reason: PassageReason
        if lexical:
            reason = "query_terms"
        elif same_section:
            reason = "same_section"
        elif hops == 1:
            reason = "neighbor"
        else:
            continue
        ranked.append((-lexical, not same_section, hops, index, node, reason))
    ranked.sort(key=lambda passage: passage[:4])
    return [
        {
            "chunkNumber": index,
            "content": {"indexedData": node.get_content(), "metadata": node.metadata},
            "reason": reason,
        }
        for _, _, _, index, node, reason in ranked[:_MAX_PASSAGES]
    ]
