"""Unit tests for the lexical retriever and the bounded rank fusion (#205)."""

from __future__ import annotations

import pytest

from indexed.core.v2.lexical import (
    IDENTIFIER_BONUS,
    LEXICAL_TIE_BREAK,
    Bm25Index,
    fused_relevance,
    identifier_present,
    literal_terms,
    quoted_identifiers,
    reciprocal_rank_fusion,
    rrf_share,
    tokenize,
)


def test_tokenize_splits_identifiers_the_same_way_on_both_sides() -> None:
    """A camel/underscore/dash identifier meets the query token on same terms."""
    query = tokenize("`DEFAULT_BATCH_SIZE` and --fail-on-empty")
    chunk = tokenize("DEFAULT_BATCH_SIZE = 64  # fail_on_empty")
    assert {"default", "batch", "size"} <= set(query)
    assert {"default", "batch", "size", "fail", "on", "empty"} <= set(chunk)


def test_tokenize_keeps_a_version_whole_beside_its_split_parts() -> None:
    """``v0.3.2`` names one release; ``v0 3 2`` names every release."""
    tokens = tokenize("indexed v0.3.2 release notes")
    assert "0.3.2" in tokens
    # The split tokens stay: other queries (and chunks) still meet on them.
    assert {"v0", "3", "2"} <= set(tokens)


def test_tokenize_emits_no_dotted_token_for_a_date() -> None:
    """``2026-12-16`` is dash-separated, so it is not a version literal."""
    assert not [token for token in tokenize("2026-12-16") if "." in token]


def test_tokenize_leaves_an_identifier_unchanged() -> None:
    """No dots, no compound token: the split-only behaviour is preserved."""
    assert tokenize("DEFAULT_BATCH_SIZE") == ["default", "batch", "size"]


def test_literal_terms_are_the_dotted_runs_in_first_seen_order() -> None:
    """Deduplicated, lowercased, order-preserving — the query's literals."""
    assert literal_terms("What changed in Indexed V0.3.2 vs indexed v0.4.0?") == (
        "0.3.2",
        "0.4.0",
    )
    assert literal_terms("v0.3.2 and again v0.3.2") == ("0.3.2",)
    assert literal_terms("no version named here") == ()
    assert literal_terms("released 2026-12-16") == ()


def test_bm25_ranks_the_chunk_holding_the_rare_identifier_first() -> None:
    """The lexical retriever's whole job: reward the exact rare term."""
    index = Bm25Index(
        {
            ("code", "a"): "def hit_rate(report): return report.hits / report.total",
            ("code", "b"): "the report formats a table of numbers for the console",
            ("wiki", "c"): "how are rate and report defined for experiments",
        }
    )
    ranked = index.top("`hit_rate` helper used by the evaluation report", limit=3)
    assert ranked[0][0] == ("code", "a")
    assert ranked[0][1] > 0.0


def test_bm25_ignores_a_chunk_with_no_query_token() -> None:
    index = Bm25Index({("code", "a"): "alpha beta", ("code", "b"): "gamma"})
    assert index.scores("delta") == {}


def test_reciprocal_rank_fusion_rewards_agreement_between_retrievers() -> None:
    fused = reciprocal_rank_fusion(
        [[("code", "a"), ("code", "b")], [("code", "a"), ("wiki", "c")]]
    )
    assert fused[("code", "a")] > fused[("code", "b")]
    assert fused[("code", "a")] > fused[("wiki", "c")]
    assert fused[("code", "b")] == fused[("wiki", "c")]


def test_rrf_share_is_bounded() -> None:
    assert rrf_share(0.0) == 0.0
    assert rrf_share(2.0 / 61.0) == pytest.approx(1.0)
    assert rrf_share(100.0) == 1.0


def test_fused_relevance_keeps_cosine_and_bounds_the_lexical_term() -> None:
    plain = fused_relevance(0.5, 0.0, identifier=False)
    assert plain == pytest.approx(0.5)
    # Even maximal lexical agreement cannot move a document by more than the
    # stated tie-break: this is the property that keeps the abstention floor
    # meaningful.
    best = fused_relevance(0.5, 2.0 / 61.0, identifier=False)
    assert best - plain == pytest.approx(LEXICAL_TIE_BREAK)
    lifted = fused_relevance(0.5, 0.0, identifier=True)
    assert lifted - plain == pytest.approx(IDENTIFIER_BONUS)


def test_quoted_identifiers_are_the_backticked_tokens_only() -> None:
    query = "What is `Sync.Batch_Size` when `sync.batch_size` is absent?"
    assert quoted_identifiers(query) == ("sync.batch_size",)
    assert quoted_identifiers("no backticks here") == ()


def test_identifier_presence_is_verbatim_and_case_insensitive() -> None:
    assert identifier_present("DEFAULT_BATCH_SIZE = 64", ("default_batch_size",))
    assert not identifier_present("the batch size default", ("default_batch_size",))
    assert not identifier_present("anything", ())


@pytest.mark.parametrize(
    "text, token, present",
    [
        ("pass --flag to it", "--flag", True),
        ("pass--flag=1", "--flag", True),
        ("pass --flags", "--flag", False),
        ("copy .env first", ".env", True),
        ("copy prod.env first", ".env", True),
        ("call foo() twice", "foo()", True),
        ("call xfoo()", "foo()", False),
        ("the user-id field", "id", True),
        ("video ideas", "id", False),
        ("video id", "id", True),
        ("使用pg_dump备份", "pg_dump", True),
        ("pg_dump를 실행", "pg_dump", True),
        ("数据备份失败", "备份", True),
        ("idéal", "id", False),
    ],
)
def test_a_quoted_token_matches_whole_words_only(
    text: str, token: str, present: bool
) -> None:
    assert identifier_present(text, (token,)) is present
