"""A hit's fused relevance is a property of (query, scope), not of ``--limit``.

Regression for the follow-up the M2 floor measurement surfaced: the CLI derives
``max_chunks = limit × 3`` (``cli/knowledge/commands/search.py``) and
``_fuse_candidates`` used to fuse at ``max_chunks × collections``. A candidate
whose BM25 rank sat deeper than that pool therefore lost its lexical RRF term at
a smaller ``--limit`` — moving its relevance across the 0.60 abstention floor,
which made ``abstained`` a property of (query, scope, limit) instead of
(query, scope).
"""

from __future__ import annotations

from typing import Dict, List

import pytest
from llama_index.core.schema import NodeWithScore, TextNode

from indexed.core.v2 import retrieval

pytestmark = pytest.mark.unit

#: The abstention floor the M2 golden set pre-registered.
FLOOR = 0.60

#: A target cosine placed so the two pool depths straddle that floor: with the
#: lexical term it scores 0.6056 (above), without it 0.598 (below).
TARGET_COSINE = 0.588


class _Docstore:
    """The one attribute of a loaded index the fusion reads."""

    def __init__(self, docs: Dict[str, TextNode]) -> None:
        self.docs = docs


class _Index:
    def __init__(self, docs: Dict[str, TextNode]) -> None:
        self.docstore = _Docstore(docs)


def _prepared(*, chunks: int = 40) -> retrieval._Prepared:
    """One collection whose target chunk is dense rank 1 but BM25 rank 20.

    Every chunk has the same token count: nineteen repeat the query token twice,
    the target repeats it once and the rest never mention it. BM25 ranks the
    target 20th while its cosine is the highest — the exact shape the old
    ``max_chunks × collections`` pool turned into a limit-dependent score.
    """
    docs: Dict[str, TextNode] = {}
    nodes: List[NodeWithScore] = []
    for position in range(chunks):
        name = f"chunk_{position:02d}"
        repeats = 0 if position >= 20 else (1 if position == 0 else 2)
        text = " ".join(["penguin"] * repeats + ["filler"] * (30 - repeats))
        node = TextNode(id_=name, text=text)
        docs[name] = node
        nodes.append(
            NodeWithScore(node=node, score=TARGET_COSINE if position == 0 else 0.50)
        )
    return retrieval._Prepared(
        name="docs",
        manifest=None,
        index=_Index(docs),
        nodes=nodes,
        git_ctx=None,
        git_filter=None,
        git_rerank_status=None,
    )


def _score_of_target(max_chunks: int) -> float:
    """The target chunk's fused relevance at one output cap."""
    ranked = retrieval._fuse_candidates(
        [_prepared()],
        "penguin",
        max_chunks=max_chunks,
        allow_lexical_only=False,
    )
    scores = {nws.node.node_id: float(nws.score) for nws in ranked["docs"]}
    assert "chunk_00" in scores, "the target must survive the output cap"
    return scores["chunk_00"]


def test_fused_relevance_does_not_depend_on_the_output_cap() -> None:
    """``--limit 1`` (max_chunks 3) and ``--limit 10`` (max_chunks 30) agree.

    The caller's output cap decides how many hits are shown; it must not decide
    what a hit is worth. Under the old pool the target scored 0.598 at the small
    cap and 0.6056 at the large one — the one value below the 0.60 floor and the
    other above it, so the same document abstained at ``--limit 1`` and answered
    at ``--limit 10``.
    """
    small = _score_of_target(3)
    large = _score_of_target(30)

    assert small == pytest.approx(large), (
        "a chunk's relevance must not move with the number of results asked "
        f"for: {small} at max_chunks=3 vs {large} at max_chunks=30"
    )
    assert small >= FLOOR, "the deeper value is the answer at every limit"
