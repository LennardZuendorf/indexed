"""The one shared result-identity projection (issue #109 slice 1).

Every surface that names a search hit — the CLI detail card, the CLI "Other
Search Query Matches" list, the ``indexed.search/1`` payload — must derive that
name the same way. These tests pin the precedence, the honesty of ``label_source``
and the URL rules: a relative hit URL is resolved ONLY against a real http(s)
base, and otherwise stays visibly relative instead of being turned into a
plausible-looking link.
"""

from __future__ import annotations

import pytest

from indexed.core.result_identity import (
    LABEL_MAX,
    PREVIEW_MAX,
    display_path,
    is_identity_text,
    preview,
    result_identity,
    strip_control,
    truncate,
)

pytestmark = pytest.mark.unit


class TestLabelPrecedence:
    def test_explicit_title_wins_over_every_other_input(self) -> None:
        ident = result_identity(
            document_id="doc-1",
            title="Release notes",
            heading="Changelog",
            text="# Some heading\nbody",
            path="/repo/docs/readme.md",
        )

        assert (ident.label, ident.label_source) == ("Release notes", "title")

    def test_heading_beats_text_and_path(self) -> None:
        ident = result_identity(
            document_id="doc-1",
            heading="Cross-engine relevance",
            text="## Output shape\nbody",
            path="/repo/docs/search.md",
        )

        assert (ident.label, ident.label_source) == (
            "Cross-engine relevance",
            "heading",
        )

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("## Output shape\n\nAgents get one payload.", "Output shape"),
            ("# Cache keyed by collection", "Cache keyed by collection"),
            ("### Deep\nbody", "Deep"),
            ("**Bold title**\nbody", "Bold title"),
            ("__Bold title__", "Bold title"),
            ("> Quoted title\nbody", "Quoted title"),
            ("# Title #\nbody", "Title"),
            ("\n\n  # Real title  \nbody", "Real title"),
        ],
    )
    def test_text_label_is_the_first_non_empty_line_without_markers(
        self, text: str, expected: str
    ) -> None:
        ident = result_identity(document_id="doc-1", text=text)

        assert (ident.label, ident.label_source) == (expected, "text")

    def test_blank_leading_lines_are_skipped(self) -> None:
        ident = result_identity(
            document_id="doc-1", text="\n \n\t\nActual first line\n"
        )

        assert ident.label == "Actual first line"

    def test_path_basename_is_used_when_there_is_no_text(self) -> None:
        ident = result_identity(document_id="doc-1", path="/repo/docs/caching.md")

        assert (ident.label, ident.label_source) == ("caching.md", "path")

    def test_a_file_url_only_input_still_yields_a_basename(self) -> None:
        ident = result_identity(document_id="doc-1", url="file:///repo/docs/caching.md")

        assert (ident.label, ident.label_source) == ("caching.md", "path")

    def test_document_id_is_the_last_resort(self) -> None:
        ident = result_identity(document_id="page-42")

        assert (ident.label, ident.label_source) == ("page-42", "id")

    def test_nothing_at_all_is_none_not_a_guess(self) -> None:
        ident = result_identity()

        assert (ident.label, ident.label_source) == (None, None)

    def test_garbage_input_never_raises(self) -> None:
        ident = result_identity(
            document_id=["not", "a", "string"],  # type: ignore[arg-type]
            title={"nested": 1},  # type: ignore[arg-type]
            heading=42,
            text=object(),  # type: ignore[arg-type]
            url=["x"],  # type: ignore[arg-type]
            path=3.14,
        )

        assert ident.label is None
        assert ident.label_source is None


class TestUrlResolution:
    def test_relative_url_resolves_against_the_reader_base_url(self) -> None:
        ident = result_identity(
            document_id="ABC-1",
            url="browse/ABC-1",
            reader={"type": "jira", "baseUrl": "https://example.atlassian.net"},
        )

        assert ident.url == "https://example.atlassian.net/browse/ABC-1"
        assert ident.resolved is True

    def test_relative_url_resolves_against_a_precomputed_base(self) -> None:
        ident = result_identity(
            document_id="page-42",
            url="page-42",
            base_url="https://outline.example/wiki/",
        )

        assert ident.url == "https://outline.example/wiki/page-42"
        assert ident.resolved is True

    def test_relative_url_without_a_base_stays_relative_and_unresolved(self) -> None:
        ident = result_identity(document_id="page-42", url="page-42")

        assert (ident.url, ident.resolved) == ("page-42", False)

    def test_a_non_http_base_is_not_a_base(self) -> None:
        ident = result_identity(
            document_id="page-42",
            url="page-42",
            reader={"type": "localFiles", "basePath": "/repo/docs"},
        )

        assert (ident.url, ident.resolved) == ("page-42", False)

    def test_absolute_url_passes_through_intact(self) -> None:
        ident = result_identity(
            document_id="p1",
            url="https://outline.example/page-42",
            reader={"type": "outline", "host": "https://other.example"},
        )

        assert (ident.url, ident.resolved) == (
            "https://outline.example/page-42",
            True,
        )

    def test_file_url_passes_through_intact(self) -> None:
        ident = result_identity(document_id="d", url="file:///repo/docs/x.md")

        assert (ident.url, ident.resolved) == ("file:///repo/docs/x.md", True)

    def test_absolute_local_path_passes_through_intact(self) -> None:
        ident = result_identity(document_id="d", url="/repo/docs/x.md")

        assert (ident.url, ident.resolved) == ("/repo/docs/x.md", True)

    def test_no_url_is_none_and_unresolved(self) -> None:
        ident = result_identity(document_id="d")

        assert (ident.url, ident.resolved) == (None, False)

    def test_garbage_reader_never_raises(self) -> None:
        ident = result_identity(document_id="d", url="page-42", reader="not-a-mapping")

        assert (ident.url, ident.resolved) == ("page-42", False)


class TestDisplaySafety:
    def test_control_characters_are_stripped_from_every_field(self) -> None:
        ident = result_identity(
            document_id="doc\x1b[31m-1",
            heading="Re\x1b[31mlease\x07 notes",
            url="/repo/\x00x.md",
            path="/repo/\x00x.md",
        )

        for value in (ident.label, ident.url, ident.path, ident.document_id):
            assert value is not None
            assert "\x1b" not in value
            assert "\x07" not in value
            assert "\x00" not in value
        assert ident.label == "Release notes"

    def test_long_labels_are_truncated_with_a_marker(self) -> None:
        ident = result_identity(document_id="d", title="x" * 400)

        assert ident.label is not None
        assert len(ident.label) <= LABEL_MAX
        assert ident.label.endswith("...")

    def test_unicode_truncation_does_not_split_a_character(self) -> None:
        ident = result_identity(document_id="d", title="é" * 400)

        assert ident.label is not None
        assert len(ident.label) <= LABEL_MAX
        assert ident.label.endswith("...")

    def test_strip_control_removes_ansi_sequences(self) -> None:
        assert strip_control("a\x1b[1mb\x07c") == "abc"


class TestPreview:
    def test_preview_collapses_whitespace_onto_one_line(self) -> None:
        assert preview("first line\n\n  second\tline  ") == "first line second line"

    def test_preview_is_capped_and_ellipsised(self) -> None:
        result = preview("word " * 200)

        assert result is not None
        assert len(result) <= PREVIEW_MAX
        assert result.endswith("...")

    def test_preview_is_none_for_empty_or_missing_text(self) -> None:
        assert preview("") is None
        assert preview("   \n\t ") is None
        assert preview(None) is None

    def test_truncate_leaves_short_text_alone(self) -> None:
        assert truncate("short", 10) == "short"


class TestDisplayPath:
    """A stored ``path`` is not always a location; a ``file://`` url is."""

    def test_a_file_url_wins_over_the_v1_store_path(self) -> None:
        assert (
            display_path(
                "docs-demo/documents/caching.md.json",
                "file:///repo/docs/caching.md",
            )
            == "/repo/docs/caching.md"
        )

    def test_percent_escapes_in_a_file_url_are_decoded(self) -> None:
        assert (
            display_path("unused", "file:///repo/docs/with%20space.md")
            == "/repo/docs/with space.md"
        )

    def test_the_path_is_used_when_there_is_no_file_url(self) -> None:
        assert display_path("/repo/docs/search.md", "page-42") == "/repo/docs/search.md"

    def test_neither_input_is_none(self) -> None:
        assert display_path(None, None) is None
        assert display_path("", "") is None


class TestMalformedAndEncodedUrls:
    """Untrusted names must not raise, and decoding must not smuggle controls."""

    def test_a_malformed_base_is_rejected_without_raising(self) -> None:
        ident = result_identity(
            document_id="page-1", url="page-1", base_url="https://[broken"
        )

        assert (ident.url, ident.resolved) == ("page-1", False)

    def test_a_malformed_document_url_does_not_raise(self) -> None:
        ident = result_identity(document_id="d", url="https://[broken")

        assert (ident.url, ident.resolved) == ("https://[broken", False)

    def test_a_malformed_reader_base_does_not_raise(self) -> None:
        ident = result_identity(
            document_id="d",
            url="browse/X",
            reader={"type": "jira", "baseUrl": "https://[broken"},
        )

        assert ident.url == "browse/X"
        assert ident.resolved is False

    def test_http_basename_ignores_query_and_fragment(self) -> None:
        ident = result_identity(
            document_id="d",
            url="https://docs.example/manual.pdf?download=1#page=3",
        )

        assert ident.label == "manual.pdf"

    def test_control_characters_decoded_from_a_url_do_not_reach_the_label(
        self,
    ) -> None:
        ident = result_identity(document_id="d", url="file:///x/a%1b%07b.md")

        assert ident.label is not None
        assert "\x1b" not in ident.label
        assert "\x07" not in ident.label
        assert ident.label.endswith(".md")

    def test_a_root_relative_url_resolves_against_the_web_base(self) -> None:
        ident = result_identity(
            document_id="ABC-1",
            url="/browse/ABC-1",
            base_url="https://example.atlassian.net",
        )

        assert (ident.url, ident.resolved) == (
            "https://example.atlassian.net/browse/ABC-1",
            True,
        )

    def test_a_root_relative_url_without_a_web_base_stays_a_local_path(self) -> None:
        ident = result_identity(document_id="d", url="/repo/docs/x.md")

        assert (ident.url, ident.resolved) == ("/repo/docs/x.md", True)


class TestIdentityText:
    """A document node's text is its name, not a passage (``order_content_first``)."""

    def test_a_chunk_that_restates_the_document_id_is_identity(self) -> None:
        assert is_identity_text(
            "docs/spec/eval/abstention-floor-2026-12-02.md",
            document_id="docs/spec/eval/abstention-floor-2026-12-02.md",
        )

    def test_a_chunk_that_restates_the_path_or_its_basename_is_identity(self) -> None:
        path = "/repo/docs/abstention-floor.md"

        assert is_identity_text(path, path=path)
        assert is_identity_text("abstention-floor.md", path=path)
        assert is_identity_text(
            "abstention-floor.md\n", document_id="docs/abstention-floor.md"
        )

    def test_a_code_header_chunk_that_is_only_the_path_is_identity(self) -> None:
        path = "/repo/tests/integration/test_abstention_floor.py"

        assert is_identity_text(f"# {path}\n", path=path)

    def test_a_chunk_that_adds_a_sentence_is_not_identity(self) -> None:
        path = "/repo/docs/abstention-floor.md"
        text = "docs/abstention-floor.md\nThe floor is measured in unified relevance."

        assert not is_identity_text(
            text, document_id="docs/abstention-floor.md", path=path
        )

    def test_missing_inputs_are_not_identity(self) -> None:
        assert not is_identity_text(None)
        assert not is_identity_text("")
        assert not is_identity_text("anything", document_id=None, path=None, url=None)
