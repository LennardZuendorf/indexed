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
        ("почему OPS-999 не работает", ("OPS-999",), False),
        ("почему v0.3.2 не работает", (), False),
        ("`pg_dump` 为什么失败", (), False),
        ("`pg_dump`为什么失败", (), False),
        ("为什么parseTrackingNumber失败", ("为什么parseTrackingNumber失败",), False),
        ("à OPS-152", ("OPS-152",), False),
        ("été OPS-152", ("OPS-152",), False),
        ("naïve OPS-152", ("OPS-152",), False),
        ("OPS-152？", ("OPS-152",), True),
        ("PostgreSQL", ("PostgreSQL",), False),
        ("iPhone", ("iPhone",), False),
        ("parseTrackingNumber", ("parseTrackingNumber",), False),
        ("GitHub OPS-152", ("GitHub", "OPS-152"), False),
        ("`PostgreSQL`", (), True),
        ("issue `#356`", (), True),
        # A module-private constant is snake_case with one underscore in it: the
        # shape no ordinary word takes, and exactly what people paste (#477).
        ("_RESPACEABLE", ("_RESPACEABLE",), True),
        ("what does _RESPACEABLE match", ("_RESPACEABLE",), False),
        # A CLI flag is an identity too: nobody asks about "--changed-since" in prose.
        ("--changed-since", ("--changed-since",), True),
        ("what does --changed-since do", ("--changed-since",), True),
        ("--changed-since OPS-152", ("--changed-since", "OPS-152"), True),
    ],
)
def test_a_question_is_parsed_into_what_can_be_checked(
    query: str, identifiers: Tuple[str, ...], bare: bool
) -> None:
    question = Question.parse(query)

    assert (question.identifiers, question.bare) == (identifiers, bare)


def test_an_overlong_token_is_not_matched_as_an_identifier() -> None:
    assert Question.parse("a_" * 50_000).identifiers == ()


@pytest.mark.parametrize(
    "query",
    [
        "#１２３",
        "issue #١٢٣",
        "#१२३",
        "#1２3",
        "OPS-１５２",
        "UN３４８０",
        "v１.２.３",
        "１_２",
        "ф_１",
    ],
)
def test_digits_outside_ascii_are_no_identifier_and_no_crash(query: str) -> None:
    scope = {"ops": loaded_chunks(_nodes({"OPS-152": "see #123", "b": "UN3480"}))}

    question = Question.parse(query)
    evidence = Evidence.gather(question, scope)

    assert (question.identifiers, question.bare) == ((), False)
    assert (evidence.document_share, evidence.named) == ({}, True)


def test_an_identifier_without_searchable_tokens_is_no_evidence() -> None:
    scope = {"ops": loaded_chunks(_nodes({"a": "see #１２３ and OPS-152"}))}

    assert identifier_share(scope, ("#１２３",)) == {}
    assert identifier_share(scope, ("#１２３", "OPS-152")) == {("ops", "a"): 1.0}


def test_an_absent_identifier_in_a_foreign_question_does_not_sink_the_scope() -> None:
    scope = {"ops": loaded_chunks(_nodes({"a": "VPN не работает"}))}
    evidence = Evidence.gather(Question.parse("почему OPS-999 не работает"), scope)

    assert evidence.share_of(("ops", "a::0"), scope["ops"].docs["a::0"]) == 0.0


def test_a_ticket_key_ranks_the_ticket_over_a_mention_of_it() -> None:
    ranked = _ranked("OPS-152", TICKETS)

    assert [document for document, _ in ranked][:2] == ["OPS-152", "OPS-171"]
    assert ranked[0][1] >= BARE_IDENTIFIER_COSINE


def test_an_identifier_nothing_carries_lowers_every_hit() -> None:
    ranked = _ranked("OPS-999", TICKETS)

    assert all(score < TICKETS[document][0] for document, score in ranked)


def test_a_product_name_the_scope_spells_differently_is_not_absent() -> None:
    documents = {
        "db": (0.55, "Restore Postgres from the nightly backup"),
        "lunch": (0.10, "Lunch is served at noon"),
    }

    ranked = _ranked("PostgreSQL", documents)

    assert ranked == _ranked("postgresql", documents)
    assert ranked[0][0] == "db" and ranked[0][1] >= 0.45


def test_a_common_product_name_does_not_lift_every_mention_to_the_floor() -> None:
    documents = {
        f"d{index}": (0.10, f"Page {index} is hosted on GitHub") for index in range(9)
    }

    assert all(score < 0.45 for _, score in _ranked("GitHub", documents))


def test_a_mixed_case_word_still_earns_its_identifier_share() -> None:
    documents = {
        "code": (0.30, "formatEta renders the arrival time"),
        "other": (0.35, "Arrival times are shown to drivers"),
    }

    assert _ranked("formatEta", documents)[0][0] == "code"


def test_a_private_constant_ranks_the_document_that_carries_it() -> None:
    """#477: a leading underscore is snake_case, not a word the embedder knows.

    Measured on this repository: ``_RESPACEABLE`` occurs only in
    ``core/v2/evidence.py``, the embedder put that chunk far below the floor, and
    the search abstained while ten documents that never contain the name filled
    the list.
    """
    documents = {
        "evidence": (0.10, '_RESPACEABLE = re.compile(r"[a-z0-9]+")'),
        "other": (0.40, "Respaceable text is joined with separators"),
    }

    ranked = _ranked("_RESPACEABLE", documents)

    assert ranked[0][0] == "evidence"
    assert ranked[0][1] >= BARE_IDENTIFIER_COSINE


def test_a_cli_flag_ranks_the_document_that_carries_it() -> None:
    """#477: ``--flag`` is an identity shape, like ``#356`` and ``OPS-152``."""
    documents = {
        "cli": (0.12, "search --changed-since keeps only files a ref touched"),
        "other": (0.44, "changed since a ref keeps only changed files"),
    }

    ranked = _ranked("--changed-since", documents)

    assert ranked[0][0] == "cli"
    assert ranked[0][1] >= BARE_IDENTIFIER_COSINE


@pytest.mark.parametrize(
    "query, document",
    [
        ("`#356`", "org/repo#356"),
        ("issue `#356`", "org/repo#356"),
        ("`OPS-152`", "OPS-152"),
    ],
)
def test_a_quoted_document_id_names_the_document(query: str, document: str) -> None:
    documents = {
        "mention": (0.40, "Unlike #356 and OPS-152, this one is about the printer"),
        document: (0.38, "Remote access drops after ten minutes"),
        "other": (0.35, "Too many open files on the label host"),
    }

    ranked = _ranked(query, documents)

    assert ranked[0][0] == document
    assert ranked[0][1] > documents[document][0]


def test_a_quoted_document_id_nobody_mentions_is_not_absent() -> None:
    scope = {
        "gh": loaded_chunks(_nodes({"org/repo#356": "VPN drops", "org/repo#7": "Jam"}))
    }
    evidence = Evidence.gather(Question.parse("`#356`"), scope)
    docs = scope["gh"].docs

    assert evidence.named
    assert [
        evidence.share_of(("gh", node_id), docs[node_id])
        for node_id in ("org/repo#356::0", "org/repo#7::0")
    ] == [1.0, 0.0]


def test_a_quoted_token_that_names_no_document_is_worth_the_full_share() -> None:
    texts = {"OPS-152": "VPN drops", "a": "run pg_dump", "b": "see OPS-152"}
    scope = {"ops": loaded_chunks(_nodes(texts))}
    evidence = Evidence.gather(Question.parse("`pg_dump` in `OPS-152`"), scope)
    docs = scope["ops"].docs

    assert {
        name: evidence.share_of(("ops", f"{name}::0"), docs[f"{name}::0"])
        for name in texts
    } == {"OPS-152": 1.0, "a": 1.0, "b": 0.5}


@pytest.mark.parametrize(
    "query, text",
    [
        ("ISO-27001", "certified to ISO 27001 since May"),
        ("SHA-256", "signed with SHA256"),
        ("SHA256", "signed with SHA-256"),
        ("UTF-8", "saved as utf8"),
        ("GPT-4", "drafted by GPT_4"),
        ("ISO-27001", "certified to ISO\n27001"),
        ("ERR_SIG_MISMATCH", "the err-sig mismatch case"),
        ("`ISO-27001`", "certified to ISO 27001 since May"),
        ("`SHA256`", "signed with SHA-256"),
        ("`iso 27001`", "certified to ISO-27001"),
        ("SHA-256", "使用SHA256签名"),
    ],
)
def test_another_spelling_of_a_bare_identifier_is_found(query: str, text: str) -> None:
    documents = {"page": (0.28, text), "other": (0.30, "Lunch is served at noon")}

    ranked = _ranked(query, documents)

    assert ranked[0][0] == "page" and ranked[0][1] >= 0.45
    assert 0.30 <= ranked[1][1] < 0.45


@pytest.mark.parametrize(
    "query, text",
    [
        ("OPS-999", "see OPS-171"),
        ("OPS-15", "see OPS-152 and OPS 152 and OPS152"),
        ("OPS-15", "see DEVOPS-15"),
        ("OPS-152", "ops closed 152 tickets"),
        ("P1-23", "see P12-3 and P123"),
        ("#356", "356 parcels"),
        ("`#356`", "356 parcels"),
        ("`OPS-15`", "see OPS-152"),
        ("`sync.batch`", "sync batch"),
    ],
)
def test_a_different_identifier_is_not_another_spelling(query: str, text: str) -> None:
    scope = {"ops": loaded_chunks(_nodes({"a": text}))}

    assert not Evidence.gather(Question.parse(query), scope).named


def test_a_spelling_variant_is_worth_less_than_the_exact_identifier() -> None:
    scope = {"ops": loaded_chunks(_nodes({"a": "ISO 27001", "b": "ISO-27001"}))}

    exact = Evidence.gather(Question.parse("ISO-27001"), scope)
    variant = Evidence.gather(Question.parse("ISO_27001"), scope)

    assert exact.document_share == {("ops", "b"): 1.0}
    assert 0.0 < max(variant.document_share.values()) <= 0.5


def test_a_ticket_key_typed_without_its_dash_names_the_ticket() -> None:
    assert _ranked("OPS160", TICKETS)[0][0] == "OPS-160"


def test_a_spelling_check_reads_only_chunks_that_hold_the_parts() -> None:
    texts = {f"d{index}": "nothing to see" for index in range(50)}
    docs = _nodes({**texts, "iso": "ISO 27001"})
    scope = {"ops": loaded_chunks(docs)}
    scope["ops"].lexical
    read: list[str] = []

    class _Watched(TextNode):
        def get_content(self, *args: object, **kwargs: object) -> str:
            read.append(self.node_id)
            return super().get_content()

    for node_id, node in docs.items():
        docs[node_id] = _Watched(id_=node_id, text=node.text, metadata=node.metadata)

    assert Evidence.gather(Question.parse("ISO-27001"), scope).named
    assert set(read) == {"iso::0"}


@pytest.mark.parametrize(
    "query, text",
    [
        ("`id`", "video idea"),
        ("`ram`", "parameter"),
        ("`OPS-152`", "see OPS-1521"),
        ("`flag`", "red_flags"),
    ],
)
def test_a_quoted_token_inside_a_longer_word_is_no_evidence(
    query: str, text: str
) -> None:
    documents = {"a": (0.10, text), "b": (0.05, "Lunch is served at noon")}

    assert all(score < 0.10 for _, score in _ranked(query, documents))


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
        ("key", "keys"),
        ("day", "days"),
        ("pay", "pays", "paying"),
        ("way", "ways"),
        ("try", "tries"),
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
