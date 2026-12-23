"""A query that names a version ranks THAT release's notes first (#463).

Release notes are near-duplicates by design — same headings, same vocabulary —
so their dense vectors sit in one tight cluster and the only discriminating term
is the version, which carries no meaning to a bag of words or a vector. The
defect: eight pages differing mainly in ``v0.x.y`` meant the named page was not
first, because a version split into ``v0 3 2`` is three high-document-frequency
tokens and the fusion's bounded tie-break (0.02) could not outrank a ~0.10 cosine
gap.

Two changes have to hold together, and this file pins both on a deterministic
scope (no model, no embeddings): ``tokenize`` keeps the version as a compound
token, and the hybrid fusion credits the literal as *evidence* — the existing
``IDENTIFIER_BONUS``, at most, document-scoped so it never contradicts the shown
order.
"""

from __future__ import annotations

from typing import Dict, List

import pytest
from llama_index.core.schema import NodeWithScore, TextNode

from indexed.core.v2 import retrieval
from tests.unit.indexed.core.v2._engine_helpers import loaded_chunks
from indexed.core.v2.evidence import (
    COVERAGE_NEUTRAL,
    COVERAGE_WEIGHT,
    literal_share,
)
from indexed.core.v2.lexical import IDENTIFIER_BONUS, LEXICAL_TIE_BREAK

pytestmark = pytest.mark.unit

#: How far term coverage may move a hit around its evidence lift, either way.
COVERAGE_DOWN = COVERAGE_WEIGHT * COVERAGE_NEUTRAL
COVERAGE_UP = COVERAGE_WEIGHT * (1.0 - COVERAGE_NEUTRAL)

#: Best-chunk cosine per document. The page that names the query's version is
#: FOURTH — the exact shape of the defect: it is reachable, it is simply ranked
#: below three near-duplicates that differ by ~0.04 cosine each.
COSINE = {
    "release-a": 0.90,
    "release-b": 0.86,
    "release-c": 0.82,
    "release-target": 0.78,
}

#: Each page's own version — a near-duplicate family that differs ONLY there.
VERSION_OF = {
    "release-a": "v0.4.0",
    "release-b": "v0.3.1",
    "release-c": "v0.3.0",
    "release-target": "v0.3.2",
}

#: The literal the query names, present in TWO of the target's three chunks.
QUERY = "indexed v0.3.2 release notes"


def _chunks(document: str) -> List[str]:
    """Three chunks per page: two name its own version, one is generic filler."""
    version = VERSION_OF[document]
    return [
        f"indexed {version} release notes",
        f"fixes that landed in indexed {version}",
        "notes about the search command",
    ]


def _prepared() -> retrieval._Prepared:
    """One collection: a family of near-duplicate release-note pages."""
    docs: Dict[str, TextNode] = {}
    nodes: List[NodeWithScore] = []
    for document in COSINE:
        for position, text in enumerate(_chunks(document)):
            node_id = f"{document}-{position}"
            node = TextNode(
                id_=node_id,
                text=text,
                metadata={"source_id": document, "chunk_number": position},
            )
            docs[node_id] = node
            # The best chunk carries the document's cosine; the rest sit below it.
            nodes.append(
                NodeWithScore(node=node, score=COSINE[document] - 0.02 * position)
            )
    return retrieval._Prepared(
        name="wiki",
        manifest=None,
        collection=loaded_chunks(docs),
        nodes=nodes,
        git_ctx=None,
        git_filter=None,
        git_rerank_status=None,
    )


def _ranked(query: str) -> List[NodeWithScore]:
    return retrieval._fuse_candidates(
        [_prepared()],
        query,
        max_chunks=100,
        allow_lexical_only=False,
    )["wiki"]


def _scores(nodes: List[NodeWithScore]) -> List[float]:
    return [float(node.score or 0.0) for node in nodes]


def _first_document(nodes: List[NodeWithScore]) -> str:
    return str(nodes[0].node.metadata["source_id"])


def _document_order(nodes: List[NodeWithScore]) -> List[str]:
    return list(dict.fromkeys(str(n.node.metadata["source_id"]) for n in nodes))


def test_version_literal_moves_its_release_from_fourth_to_first() -> None:
    """The named page is cosine rank 4 and final rank 1 — by evidence."""
    ranked = _ranked(QUERY)

    assert _first_document(ranked) == "release-target", (
        "the page that names the query's version must rank first"
    )
    target = next(
        node for node in ranked if node.node.metadata["source_id"] == "release-target"
    )
    lift = float(target.score or 0.0) - COSINE["release-target"]
    ceiling = IDENTIFIER_BONUS + LEXICAL_TIE_BREAK + COVERAGE_UP
    assert IDENTIFIER_BONUS <= lift <= ceiling + 1e-9, (
        "the literal must travel as evidence (the bounded IDENTIFIER_BONUS), "
        f"not as the tie-break; measured lift {lift}"
    )


def test_shown_scores_stay_descending_with_the_shown_order() -> None:
    """A row must never display a score that contradicts its position (#451)."""
    scores = _scores(_ranked(QUERY))

    assert scores == sorted(scores, reverse=True)


def test_every_chunk_of_a_document_gets_the_same_evidence_lift() -> None:
    """Document-scoped: even a chunk that never names the version is lifted."""
    ranked = _ranked(QUERY)
    target = [
        (float(node.score or 0.0), float(node.node.metadata["chunk_number"]))
        for node in ranked
        if node.node.metadata["source_id"] == "release-target"
    ]

    assert len(target) == 3
    # The document's cosine falls 0.02 per position; the same lift applies to
    # all three, INCLUDING the filler chunk that does not contain the version
    # itself — the evidence is about the document, not about the passage.
    for score, position in target:
        lift = score - (COSINE["release-target"] - 0.02 * position)
        assert (
            IDENTIFIER_BONUS - COVERAGE_DOWN
            <= lift
            <= IDENTIFIER_BONUS + LEXICAL_TIE_BREAK + COVERAGE_UP
        )


def test_a_literal_the_scope_does_not_contain_is_inert() -> None:
    """No literal in the scope -> top == 0 -> the document order is unchanged."""
    absent = _ranked("indexed v9.9.9 release notes")
    unnamed = _ranked("indexed release notes")

    assert _first_document(absent) == "release-a"
    assert max(_scores(absent)) < COSINE["release-a"] + LEXICAL_TIE_BREAK + 1e-9
    # The dense order the defect started from, unchanged by a literal nobody has.
    assert _document_order(absent) == _document_order(unnamed)


def _chunk_store(docs: Dict[str, str]) -> Dict[str, TextNode]:
    """A collection's chunks, keyed as the docstore keys them."""
    return {
        node_id: TextNode(id_=node_id, text=text, metadata={"source_id": node_id})
        for node_id, text in docs.items()
    }


def test_a_neighbouring_version_is_not_evidence() -> None:
    """``v0.3.20`` contains ``0.3.2`` as a substring, not as a token."""
    docs = {
        "release-target": "indexed v0.3.2 release notes",
        "release-neighbour": "indexed v0.3.20 release notes",
        "release-far": "indexed release notes",
    }
    share = literal_share({"wiki": loaded_chunks(_chunk_store(docs))}, ("0.3.2",))

    assert share.get(("wiki", "release-target")) == 1.0
    assert ("wiki", "release-neighbour") not in share, (
        "a longer dotted run that happens to contain the literal must not vouch "
        "for the release the question did not name"
    )
    assert ("wiki", "release-far") not in share


def test_identifier_and_literal_evidence_share_one_budget() -> None:
    """Quoted identifier + named literal is still ONE ``IDENTIFIER_BONUS``."""
    from indexed.core.v2.lexical import fused_relevance

    base = 0.50
    identifier_only = fused_relevance(base, 0.0, identifier=True)
    literal_only = fused_relevance(base, 0.0, identifier=False, literal_share=1.0)
    both = fused_relevance(base, 0.0, identifier=True, literal_share=1.0)

    assert both - base <= IDENTIFIER_BONUS + 1e-9, (
        f"evidence lift {both - base} exceeds the constant the floor margin "
        f"({IDENTIFIER_BONUS}) was measured against"
    )
    assert both == pytest.approx(identifier_only)
    assert both == pytest.approx(literal_only)
