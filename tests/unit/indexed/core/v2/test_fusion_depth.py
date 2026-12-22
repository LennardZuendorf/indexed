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

from types import SimpleNamespace
from typing import Dict, List

import pytest
from llama_index.core.schema import NodeWithScore, QueryBundle, TextNode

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


def test_git_score_without_raw_cosine_cannot_supply_typed_evidence() -> None:
    entry = _prepared(chunks=1)
    node = TextNode(id_="chunk_00", text="ERR_SYNC means the replica lagged.")
    entry.index.docstore.docs[node.node_id] = node
    entry.manifest = SimpleNamespace(reader=SimpleNamespace(model_dump=lambda: {}))
    entry.nodes = [NodeWithScore(node=node, score=0.9)]
    entry.raw_dense_scores = {node.node_id: None}
    entry.query_bundle = QueryBundle("ERR_SYNC", embedding=[1.0, 0.0])
    entry.score_threshold = 0.0
    verified: set[tuple[str, str]] = set()

    ranked = retrieval._fuse_candidates(
        [entry],
        "ERR_SYNC",
        max_chunks=1,
        allow_lexical_only=True,
        verified_keys=verified,
    )

    assert ranked["docs"][0].score == pytest.approx(0.92)
    assert not verified


def _release_candidates(rows):
    nodes = [
        NodeWithScore(
            node=TextNode(id_=node_id, text=text, metadata={"source_id": document}),
            score=score,
        )
        for node_id, document, text, score in rows
    ]
    return retrieval._Prepared(
        name="docs",
        manifest=SimpleNamespace(reader=SimpleNamespace(model_dump=lambda: {})),
        index=_Index({row.node.node_id: row.node for row in nodes}),
        nodes=nodes,
        git_ctx=None,
        git_filter=None,
        git_rerank_status=None,
        query_bundle=QueryBundle("v0.3.2", embedding=[1.0, 0.0]),
        raw_dense_scores={row.node.node_id: row.score for row in nodes},
    )


@pytest.mark.parametrize(
    ("floor", "expected"),
    [
        # The answer takes over the score its filename chunk earned the document.
        (0.45, [("a-content", pytest.approx(0.95)), ("b-content", 0.70)]),
        (0.92, [("a-name", 0.95), ("a-content", 0.90)]),
    ],
)
def test_verified_representative_reserves_room_under_a_crowded_cap(
    monkeypatch, floor, expected
):
    from indexed.core.v2 import lexical

    monkeypatch.setattr(lexical, "fused_relevance", lambda score, rrf, **_: score)
    entry = _release_candidates(
        [
            ("a-name", "rivet-v0.3.2.md", "rivet-v0.3.2.md", 0.95),
            ("a-content", "rivet-v0.3.2.md", "# Rivet v0.3.2 release", 0.90),
            ("b-content", "guide", "Deployment procedures", 0.70),
        ]
    )
    ranked = retrieval._fuse_candidates(
        [entry],
        "What changed in v0.3.2?",
        max_docs=2,
        max_chunks=2,
        allow_lexical_only=False,
        presentation_floor=floor,
    )["docs"]
    assert [(row.node.node_id, row.score) for row in ranked] == expected


def test_verified_version_beats_wrong_identity_at_both_output_caps():
    entry = _release_candidates(
        [
            ("wrong-name", "rivet-v0.3.2.1.md", "rivet-v0.3.2.1.md", 0.88),
            ("wrong-content", "rivet-v0.3.2.1.md", "# Rivet v0.3.2.1 release", 0.78),
            ("gold", "rivet-v0.3.2.md", "# Rivet v0.3.2 release", 0.66),
        ]
    )

    def rank(cap):
        return retrieval._fuse_candidates(
            [entry],
            "What changed in v0.3.2?",
            max_docs=cap,
            max_chunks=cap,
            allow_lexical_only=False,
            presentation_floor=0.45,
        )["docs"]

    narrow, wide = rank(1), rank(4)
    assert [row.node.node_id for row in narrow] == ["gold"]
    assert [row.node.node_id for row in wide] == ["gold", "wrong-content"]
    assert narrow[0].score == wide[0].score
    assert 0.81 <= wide[0].score <= 0.83


def test_typed_relevance_ties_use_the_canonical_node_id(monkeypatch):
    from indexed.core.v2 import lexical

    monkeypatch.setattr(lexical, "fused_relevance", lambda score, rrf, **_: score)
    entry = _release_candidates(
        [
            ("z-content", "z", "# Rivet v0.3.2 release", 0.8),
            ("a-content", "a", "Unrelated content", 0.8),
        ]
    )
    ranked = retrieval._fuse_candidates(
        [entry],
        "What changed in v0.3.2?",
        max_docs=2,
        max_chunks=2,
        allow_lexical_only=False,
    )["docs"]
    assert [row.node.node_id for row in ranked] == ["a-content", "z-content"]


@pytest.mark.parametrize(
    ("text", "bonus"),
    [
        ("ERR_ALPHA and ERR_BETA mean the retry failed", 0.15),
        ("ERR_ALPHA means the retry failed", 0.0),
        ("ERR_ALPHAX and ERR_BETA mean the retry failed", 0.0),
        ("ERR_ALPHA-ERR_BETA.md", 0.0),
    ],
)
def test_fusion_lifts_only_same_passage_support_once(text, bonus):
    entry = _release_candidates([("passage", "rivet-v0.3.2-v0.3.4.md", text, 0.6)])
    nodes = retrieval._fuse_candidates(
        [entry],
        "Compare `ERR_ALPHA`, `ERR_BETA`, `ERR_ALPHA`",
        max_chunks=1,
        allow_lexical_only=False,
    )
    assert nodes["docs"][0].score == pytest.approx(0.62 + bonus)


def test_unverified_typed_request_keeps_ordinary_fusion_ties(monkeypatch):
    from indexed.core.v2 import lexical

    monkeypatch.setattr(lexical, "fused_relevance", lambda score, rrf, **_: score)
    entry = _release_candidates(
        [
            ("z-content", "z", "An example mentions v0.3.2 somewhere.", 0.8),
            ("a-content", "a", "Unrelated content", 0.8),
        ]
    )
    ranked = retrieval._fuse_candidates(
        [entry],
        "What changed in v0.3.2?",
        max_docs=2,
        max_chunks=2,
        allow_lexical_only=False,
    )["docs"]
    assert [row.node.node_id for row in ranked] == ["z-content", "a-content"]


@pytest.mark.parametrize("cap", [1, 4])
@pytest.mark.parametrize(
    "other", ["data-guide.md", "other-v0.3.2.1.md", "rivet-v0.3.2.md"]
)
def test_unrelated_or_independent_identity_keeps_its_normal_rank(other, cap):
    entry = _release_candidates(
        [
            ("other-name", other, other, 0.88),
            ("other-content", other, "# Deployment procedures", 0.78),
            ("gold", "/reference/rivet-v0.3.2.md", "# Rivet v0.3.2 release", 0.66),
        ]
    )
    ranked = retrieval._fuse_candidates(
        [entry],
        "Rivet v0.3.2 release notes",
        max_docs=cap,
        max_chunks=cap,
        allow_lexical_only=False,
        presentation_floor=0.45,
    )["docs"]
    # A sibling naming the same version is lifted whole, filler chunk included.
    rest = ["other-content", "gold"] if other == "rivet-v0.3.2.md" else []
    assert [row.node.node_id for row in ranked] == (
        ["other-name"]
        if cap == 1
        else ["other-name", *(rest or ["gold", "other-content"])]
    )


def test_an_issue_description_answers_ahead_of_its_title():
    url = "https://tracker.example/browse/SYNC-1"
    entry = _release_candidates(
        [
            ("title", "SYNC-1", "SYNC-1 : Sync stalls after a failover", 0.71),
            ("body", "SYNC-1", "The cursor advanced before the commit.", 0.48),
        ]
    )
    for number, row in enumerate(entry.nodes):
        row.node.metadata.update(url=url, chunk_number=number)
    entry.nodes[1].node.metadata["_jira_primary_description"] = True
    reader = {"type": "jiraCloud", "baseUrl": "https://tracker.example"}
    entry.manifest = SimpleNamespace(reader=SimpleNamespace(model_dump=lambda: reader))

    body, title = retrieval._fuse_candidates(
        [entry], "What caused SYNC-1?", max_chunks=2, allow_lexical_only=False
    )["docs"]

    assert [body.node.node_id, title.node.node_id] == ["body", "title"]
    assert body.score > title.score == pytest.approx(0.71 + 0.15, abs=0.021)


def test_a_weak_defining_passage_never_drops_its_document():
    entry = _release_candidates(
        [
            ("usage", "config.py", "ERR_SYNC is returned on lag.", 0.70),
            ("definition", "config.py", "ERR_SYNC means the replica lagged.", 0.30),
            ("other", "guide.md", "Deployment procedures", 0.60),
        ]
    )
    ranked = retrieval._fuse_candidates(
        [entry], "ERR_SYNC", max_docs=1, max_chunks=2, allow_lexical_only=False
    )["docs"]

    assert [row.node.node_id for row in ranked] == ["usage", "definition"]
