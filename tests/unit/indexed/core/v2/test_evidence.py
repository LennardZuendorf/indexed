"""What a question names and covers, checked against a small in-memory scope."""

from __future__ import annotations

from typing import Dict, Tuple

import pytest
from llama_index.core.schema import NodeWithScore, TextNode

from indexed.core.v2 import retrieval
from indexed.core.v2.evidence import (
    BARE_IDENTIFIER_COSINE,
    COVERAGE_NEUTRAL,
    COVERAGE_WEIGHT,
    Evidence,
    Question,
    identifier_share,
    stem,
    term_coverage,
)
from indexed.core.v2.lexical import Bm25Index, LexicalShard, tokenize
from tests.unit.indexed.core.v2._engine_helpers import loaded_chunks

pytestmark = pytest.mark.unit

#: ``document -> (cosine, text)``: the embedder prefers the wrong ticket.
TICKETS = {
    "OPS-171": (0.40, "Printer on dock 4 jams, unlike OPS-152 which was the VPN"),
    "OPS-152": (0.12, "Remote access drops after ten minutes"),
    "OPS-160": (0.35, "Too many open files on the label host"),
}


def _nodes(texts: Dict[str, str]) -> Dict[str, TextNode]:
    return {
        f"{document}::0": TextNode(
            id_=f"{document}::0", text=text, metadata={"source_id": document}
        )
        for document, text in texts.items()
    }


def _ranked(
    query: str, documents: Dict[str, Tuple[float, str]]
) -> list[Tuple[str, float]]:
    docs = _nodes({name: text for name, (_, text) in documents.items()})
    prepared = retrieval._Prepared(
        name="ops",
        manifest=None,
        collection=loaded_chunks(docs),
        nodes=[
            NodeWithScore(node=docs[f"{name}::0"], score=cosine)
            for name, (cosine, _) in documents.items()
        ],
        git_ctx=None,
        git_filter=None,
        git_rerank_status=None,
    )
    fused = retrieval._fuse_candidates(
        [prepared], query, max_chunks=10, allow_lexical_only=True
    )
    return [(n.node.metadata["source_id"], float(n.score or 0.0)) for n in fused["ops"]]


@pytest.mark.parametrize(
    "query, identifiers, bare",
    [
        ("OPS-152", ("OPS-152",), True),
        ("issue #356", ("#356",), True),
        ("MAX_OVERBOOKING", ("MAX_OVERBOOKING",), True),
        ("UN3480", ("UN3480",), True),
        ("what calls parseTrackingNumber", ("parseTrackingNumber",), False),
        ("`pg_dump`", (), True),
        ("v0.3.2", (), True),
        ("release notes for v0.3.2", (), False),
        ("how do I add a colleague", (), False),
        ("dock 4 printer", (), False),
        ("", (), False),
    ],
)
def test_a_question_is_parsed_into_what_can_be_checked(
    query: str, identifiers: Tuple[str, ...], bare: bool
) -> None:
    question = Question.parse(query)

    assert (question.identifiers, question.bare) == (identifiers, bare)


def test_an_overlong_token_is_not_matched_as_an_identifier() -> None:
    assert Question.parse("a_" * 50_000).identifiers == ()


def test_a_ticket_key_ranks_the_ticket_over_a_mention_of_it() -> None:
    ranked = _ranked("OPS-152", TICKETS)

    assert [document for document, _ in ranked][:2] == ["OPS-152", "OPS-171"]
    assert ranked[0][1] >= BARE_IDENTIFIER_COSINE


def test_an_identifier_nothing_carries_lowers_every_hit() -> None:
    ranked = _ranked("OPS-999", TICKETS)

    assert all(score < TICKETS[document][0] for document, score in ranked)


def test_a_longer_identifier_is_not_a_mention_of_a_shorter_one() -> None:
    scope = {"ops": loaded_chunks(_nodes({"a": "see OPS-1521", "b": "see OPS-152"}))}

    assert identifier_share(scope, ("OPS-152",)) == {("ops", "b"): 1.0}


def test_an_identifier_shape_that_everyone_uses_is_weak_evidence() -> None:
    texts = {f"d{index}": "hosted on GitHub" for index in range(9)}
    scope = {"ops": loaded_chunks(_nodes({**texts, "rare": "formatEta helper"}))}

    common = identifier_share(scope, ("GitHub",))[("ops", "d0")]
    rare = identifier_share(scope, ("formatEta",))[("ops", "rare")]

    assert common < 0.2 < rare == 1.0


def test_coverage_counts_words_the_scope_never_uses_against_a_hit() -> None:
    scope = {"ops": loaded_chunks(_nodes({"a": "rotate the token", "b": "lunch"}))}

    full = term_coverage(scope, Question.parse("rotating tokens").terms)
    partial = term_coverage(scope, Question.parse("rotating kubernetes tokens").terms)

    assert full == {("ops", "a::0"): pytest.approx(1.0)}
    assert partial[("ops", "a::0")] < 0.6


def test_a_question_without_checkable_words_is_left_alone() -> None:
    scope = {"ops": loaded_chunks(_nodes({"a": "rotate the token"}))}
    evidence = Evidence.gather(Question.parse("как это работает"), scope)

    assert evidence.coverage_lift(("ops", "a::0")) == 0.0


def test_coverage_is_bounded() -> None:
    scope = {"ops": loaded_chunks(_nodes({"a": "rotate token", "b": "lunch"}))}
    evidence = Evidence.gather(Question.parse("rotate token"), scope)

    assert evidence.coverage_lift(("ops", "a::0")) == pytest.approx(
        COVERAGE_WEIGHT * (1 - COVERAGE_NEUTRAL)
    )
    assert evidence.coverage_lift(("ops", "b::0")) == pytest.approx(
        -COVERAGE_WEIGHT * COVERAGE_NEUTRAL
    )


@pytest.mark.parametrize(
    "words",
    [
        ("rotate", "rotates", "rotated", "rotating"),
        ("policy", "policies"),
        ("stop", "stops", "stopped", "stopping"),
        ("class", "classes"),
    ],
)
def test_inflections_share_a_stem(words: Tuple[str, ...]) -> None:
    assert len({stem(word) for word in words}) == 1


def test_sharded_bm25_equals_one_pooled_index() -> None:
    texts = {
        "a": {"1": "penguin penguin lake", "2": "walrus v0.3.2"},
        "b": {"1": "penguin", "3": "lake lake house"},
    }
    pooled = Bm25Index(
        {(c, n): t for c, chunks in texts.items() for n, t in chunks.items()}
    )
    sharded = Bm25Index.over({c: LexicalShard(chunks) for c, chunks in texts.items()})

    for query in ("penguin lake", "v0.3.2 walrus walrus", "absent", ""):
        assert sharded.top(query, 10) == pooled.top(query, 10)


def test_bm25_is_the_textbook_formula() -> None:
    import math

    texts = {
        ("c", "1"): "penguin penguin lake",
        ("c", "2"): "walrus",
        ("c", "3"): "a b",
    }
    average = sum(len(tokenize(text)) for text in texts.values()) / 3
    idf = math.log((3 - 1 + 0.5) / (1 + 0.5) + 1)
    expected = idf * 2 * 2.2 / (2 + 1.2 * (0.25 + 0.75 * 3 / average))

    assert Bm25Index(texts).scores("penguin") == {("c", "1"): pytest.approx(expected)}
