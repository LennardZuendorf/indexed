"""Text reference extraction and the node id format of the knowledge graph."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import pytest

from indexed.protocols.links import (
    NodeKey,
    Proof,
    Reference,
    format_node_id,
    parse_node_id,
    reference_to_dict,
)
from indexed.utils.links import (
    EXTRACTOR_VERSION,
    QUOTE_LIMIT,
    extract_references,
    normalise_url,
)

pytestmark = pytest.mark.unit

REPO = "github.com/LennardZuendorf/indexed"
OURS = "item|github.com/lennardzuendorf/indexed"
SOURCE = NodeKey("item", REPO, "1")
SHA = "0dc0e5b4dc84f155319518a3732113af6fa47525"
SNAPSHOT = Path(__file__).parents[4] / "eval/links/snapshot/items.jsonl"


def refs(text: str, repo: str | None = REPO, source: NodeKey = SOURCE):
    return extract_references(
        text, source=source, field="body", locator="https://example.test/1", repo=repo
    )


def targets(text: str, repo: str | None = REPO, source: NodeKey = SOURCE):
    return [
        format_node_id(r.target.kind, r.target.namespace, r.target.id)
        for r in refs(text, repo, source)
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("see #12.", f"{OURS}|12"),
        ("(#12)", f"{OURS}|12"),
        ("urllib3/urllib3#3763", "item|github.com/urllib3/urllib3|3763"),
        ("https://github.com/o/r/issues/7", "item|github.com/o/r|7"),
        ("https://github.com/o/r/pull/7#issuecomment-99", "item|github.com/o/r|7"),
        ("https://github.com/o/r/pull/7/files#diff-30b6", "item|github.com/o/r|7"),
        ("https://redirect.github.com/o/r/pull/7", "item|github.com/o/r|7"),
        (f"https://github.com/o/r/commit/{SHA}", f"commit||{SHA}"),
        (f"https://github.com/o/r/pull/7/commits/{SHA}", f"commit||{SHA}"),
        (
            f"https://github.com/o/r/blob/{SHA}/.github/Tech%20a.md#rules",
            "file|github.com/o/r|.github/Tech%20a.md",
        ),
        ("ABC-123", "ticket||ABC-123"),
        ("https://Jira.Example.com/browse/ABC-123", "ticket|jira.example.com|ABC-123"),
        (
            "https://ws.slack.com/archives/C0AB1/p1700000000000200",
            "slack_message|ws.slack.com/C0AB1|1700000000.000200",
        ),
        (
            "HTTPS://Docs.Example.com:443/Page/#top",
            "url||https://docs.example.com/Page",
        ),
        (
            "https://github.com/o/r/releases",
            "url||https://github.com/o/r/releases",
        ),
        (
            "https://github.com/o/r/commit/0dc0e5b",
            "url||https://github.com/o/r/commit/0dc0e5b",
        ),
    ],
)
def test_key_forms(text: str, expected: str) -> None:
    assert targets(text) == [expected]


@pytest.mark.parametrize(
    "text",
    [
        "a heading ## 12",
        "PR#12",
        "&#8203;",
        "#0",
        "#12abc",
        "#١٢",
        "ABC-١",
        "CVE-2025-1234",
        "feature/ABC-1-fix",
        "[anchor](#12) and [relative](docs/ABC-1.md)",
        "![badge](https://img.example.com/ABC-1.svg)",
        "mail@example.com mailto:a@b.co ftp://x/#1",
        "http://[broken",
    ],
)
def test_non_references(text: str) -> None:
    assert targets(text) == []


def test_enterprise_host_comes_from_repo() -> None:
    repo = "ghe.example.com/o/r"
    assert targets("#4 a/b#2 https://ghe.example.com/a/b/pull/3", repo, SOURCE) == [
        "item|ghe.example.com/o/r|4",
        "item|ghe.example.com/a/b|2",
        "item|ghe.example.com/a/b|3",
    ]


def test_link_text_is_not_scanned() -> None:
    body = next(
        row["body"]
        for row in map(json.loads, SNAPSHOT.read_text("utf-8").splitlines())
        if row["number"] == 170
    )
    anchor = (
        '(<a href="https://redirect.github.com/actions/download-artifact/issues/472">'
        "#472</a>)"
    )
    assert anchor in body
    assert targets(anchor) == ["item|github.com/actions/download-artifact|472"]
    found = targets(body)
    assert "item|github.com/actions/download-artifact|472" in found
    assert f"{OURS}|472" not in found


@pytest.mark.parametrize(
    "text",
    [
        "[#472](https://github.com/o/r/pull/9)",
        '[ABC-1 [#2]](https://github.com/o/r/pull/9 "title #3")',
        "[#472](<https://github.com/o/r/pull/9>)",
        "[![#472](https://img.example.com/a.png)](https://github.com/o/r/pull/9)",
        "<a href='https://github.com/o/r/pull/9'><code>#472</code>\nABC-1</a>",
        "<A HREF=https://github.com/o/r/pull/9>#472</A>",
        "[#472][one]\n\n[one]: https://github.com/o/r/pull/9",
        "[#472][]\n\n[#472]: <https://github.com/o/r/pull/9> 'ABC-1'",
        "[#472]\n\n[#472]: https://github.com/o/r/pull/9",
    ],
)
def test_only_the_link_target_counts(text: str) -> None:
    assert targets(text) == ["item|github.com/o/r|9"]


def _case(name: str, text: str, *expected: str):
    return pytest.param(text, list(expected), id=name)


def _url_only(url: str, name: str):
    return _case(name, url, f"url||{url}")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        _case(
            "brackets_that_are_not_links",
            "[#5] [#2][nowhere] [#3] (note)",
            f"{OURS}|5",
            f"{OURS}|2",
            f"{OURS}|3",
        ),
        _case("unclosed_comment_at_line_start", "<!-- template\n#9"),
        _case("a_node_does_not_mention_itself", "#1 and #2", f"{OURS}|2"),
        _case(
            "unclosed_code_tag_hides_its_block",
            "the <code> tag, then #13\n\nand #14",
            f"{OURS}|14",
        ),
        # CommonMark, and so GitHub, shows this as text: its ``#5`` is really ours.
        _case(
            "unescaped_parens_in_a_title",
            "[#5](https://github.com/o/x/pull/5 (a (b) c))",
            f"{OURS}|5",
            "item|github.com/o/x|5",
        ),
        _case(
            "deeply_nested_destination",
            "[#5](https://e.com/a(b(c(d)))e)",
            "url||https://e.com/a(b(c(d)))e",
        ),
        _case(
            "browse_on_atlassian",
            "https://a.atlassian.net/x/browse/AB-1",
            "ticket|a.atlassian.net|AB-1",
        ),
        _case(
            "browse_on_jira_path",
            "https://jira.x/jira/browse/AB-1",
            "ticket|jira.x|AB-1",
        ),
        _url_only("https://x.test/tree/browse/AB-1", "browse_elsewhere"),
        _case(
            "slack_label_spans_lines",
            "<https://ws.slack.com/archives/C0AB1/p1700000000000200|see #5\nand ABC-1>",
            "slack_message|ws.slack.com/C0AB1|1700000000.000200",
        ),
        _case(
            "bare_url_keeps_underscores_and_stars",
            f"https://github.com/o/r/blob/{SHA}/__init__.py **x**",
            "file|github.com/o/r|__init__.py",
        ),
        # A branch may hold "/", so where the path starts would be a guess.
        *(
            _url_only(f"https://github.com/o/r/blob/{ref}/src/a.py", f"blob_{ref}")
            for ref in ["main", "master/fix", "feature/x", "v1.2", "0dc0e5b"]
        ),
        _case("markdown_drops_indented_code", "subject\n\n    Fixes #12"),
    ],
)
def test_targets_of_a_text(text: str, expected: list[str]) -> None:
    assert targets(text) == expected


def test_bare_number_without_repo_stays_unresolved() -> None:
    assert targets("#12 and O/R#3", repo=None) == [
        "item||12",
        "item|github.com/o/r|3",
    ]


def test_html_attributes_are_not_scanned() -> None:
    assert targets('<img alt="ABC-1" src="https://x.test/#2"><a name="ABC-3">') == []


def test_code_and_comments_skipped() -> None:
    text = "\n".join(
        [
            "`#21` ``a ` #2`` <code>#3</code> <pre>\n#4\n</pre>",
            "<!-- #5",
            "ABC-6 --> visible #7",
            "```python",
            "#8 https://github.com/o/r/pull/8",
            "```",
            "  > ~~~~",
            "  > #9",
            "  > ~~~",
            "  > ~~~~",
            "a lone ` then #10",
            "",
            "and another ` after a blank line",
            "text <!-- unclosed #11",
            "````",
            "#12 never closed",
        ]
    )
    assert targets(text) == [f"{OURS}|7", f"{OURS}|10", f"{OURS}|11"]


def test_slack_permalink_and_wrapped_form() -> None:
    url = (
        "https://ws.slack.com/archives/C0AB1/p1700000000000200"
        "?thread_ts=1699999999.000100&cid=C0AB1"
    )
    for text in (url, f"<{url}>", f"<{url}|see ABC-1 and #2>"):
        (ref,) = refs(text)
        assert ref.target == NodeKey(
            "slack_message", "ws.slack.com/C0AB1", "1700000000.000200"
        )
        assert "thread_ts=1699999999.000100" in ref.proof.quote


def test_utf8_is_only_a_ticket_reference() -> None:
    (ref,) = refs("Files are read as UTF-8 here.")
    assert ref.target == NodeKey("ticket", "", "UTF-8")
    assert ref.relation == "mentions"
    assert ref.proof.quote == "Files are read as UTF-8 here."


def test_quote_is_verbatim() -> None:
    text = "Intro\r\n  Unlike **#12**, this `x`  keeps\tspacing.  \r\nOutro"
    (ref,) = refs(text)
    assert ref.proof == Proof(
        kind="text",
        field="body",
        locator="https://example.test/1",
        quote="Unlike **#12**, this `x`  keeps\tspacing.",
        truncated=False,
    )
    assert ref.proof.quote in text
    assert ref.source == SOURCE


def test_long_line_is_cut_around_the_token() -> None:
    text = "a " * 400 + "#12 " + "b " * 400
    (ref,) = refs(text)
    assert ref.proof.truncated
    assert len(ref.proof.quote) <= QUOTE_LIMIT
    assert "#12" in ref.proof.quote and ref.proof.quote in text


def test_one_reference_per_target_in_text_order() -> None:
    text = (
        "ABC-1 then #2, ABC-1 again, https://github.com/LennardZuendorf/indexed/pull/2"
    )
    assert targets(text) == ["ticket||ABC-1", f"{OURS}|2"]
    assert refs(text)[1].proof.quote == text


def test_url_credentials_and_punctuation_are_dropped() -> None:
    assert targets("(https://u:p@example.com:8443/a_(b)).") == [
        "url||https://example.com:8443/a_(b)"
    ]
    assert normalise_url("https://[::1]:80/x/") == "https://[::1]:80/x"
    assert normalise_url("https://example.com/?q=1#f") == "https://example.com?q=1"
    assert normalise_url("notaurl") is None
    assert normalise_url("https://example.com:99999/") is None


def test_node_id_round_trips_quotes_and_pipes() -> None:
    namespace, ident = "local", '/tmp/a "b"|c%20\td\u00a0e\nf'
    node_id = format_node_id("file", namespace, ident)
    assert node_id.count("|") == 2 and '"' not in node_id
    assert not any(c.isspace() for c in node_id)
    assert parse_node_id(node_id) == NodeKey("file", namespace, ident)


@pytest.mark.parametrize("text", ["", "item|x", "a|b|c|d", "nope||1", "item||"])
def test_bad_node_id_is_rejected(text: str) -> None:
    with pytest.raises(ValueError):
        parse_node_id(text)


def test_repository_case_is_folded() -> None:
    assert format_node_id("item", "GitHub.com/O/R", "1") == "item|github.com/o/r|1"
    assert (
        format_node_id("file", "GitHub.com/O/R", "A.py") == "file|github.com/o/r|A.py"
    )
    assert format_node_id("ticket", "Jira.X", "AB-1") == "ticket|jira.x|AB-1"
    assert (
        format_node_id("slack_message", "WS.Slack.com/C0A", "1.2")
        == "slack_message|ws.slack.com/C0A|1.2"
    )
    assert targets(f"https://GitHub.com/O/R/blob/{SHA}/Src/A.py") == [
        "file|github.com/o/r|Src/A.py"
    ]


def test_reference_to_dict() -> None:
    ref = Reference(
        source=SOURCE,
        relation="closes",
        target=NodeKey("item", REPO, "2"),
        proof=Proof("api", "closingIssuesReferences", "https://x.test", "", False),
    )
    assert reference_to_dict(ref) == {
        "source": f"{OURS}|1",
        "relation": "closes",
        "target": f"{OURS}|2",
        "proof": {
            "kind": "api",
            "field": "closingIssuesReferences",
            "locator": "https://x.test",
            "quote": "",
            "truncated": False,
        },
    }


def test_extractor_version() -> None:
    assert EXTRACTOR_VERSION == 1


OTHER = "https://github.com/o/x/pull/5"
THEIRS = "item|github.com/o/x|5"


@pytest.mark.parametrize(
    "text",
    [
        f'[#5]({OTHER} "fix \\"x\\"")',
        f'[#5]({OTHER} "fix\nx")',
        f"[#5]({OTHER} (a \\(b\\) c))",
        f"[fix \\] #5]({OTHER})",
        f"[a [b [c]] #5]({OTHER})",
        f'<a title="a>b" href="{OTHER}">#5</a>',
        f'<a href="{OTHER}">\n#5\nclick',
        f'see <a href="{OTHER}">\n#5\nclick',
        f"[see https://e.com/#5]({OTHER})",
    ],
)
def test_hostile_link_syntax_keeps_only_the_target(text: str) -> None:
    assert targets(text) == [THEIRS]


@pytest.mark.parametrize(
    "text",
    [
        "```\n> ```\nsee #5\n```\nreal #6",
        "```\n    ```\n#5\n```\nreal #6",
        "- ```py\n  a\n\n  #5\n  ```\n\nreal #6",
        "> ```\n> #5\n\nreal #6",
        "    #5\n\nreal #6",
        "<details>\n<pre>\n\n#5\n\n</pre>\n</details>\n\nreal #6",
    ],
)
def test_code_blocks_stay_in_step(text: str) -> None:
    assert targets(text) == [f"{OURS}|6"]


@pytest.mark.parametrize(
    "text",
    [
        r"\#5",
        r"o/r\#5",
        r"<p>o/r\#5</p>",
        "    https://github.com/o/r/pull/5",
        "see docs/a.md#4 and src/x.py#12",
    ],
)
def test_escapes_indented_code_and_file_anchors(text: str) -> None:
    assert targets(text) == []


@pytest.mark.parametrize("text", ["[Note]: this closes #6", "[^1]: see #6"])
def test_lines_that_only_look_like_definitions_are_read(text: str) -> None:
    assert targets(text) == [f"{OURS}|6"]


def test_table_cells_and_cr_newlines_quote_their_line() -> None:
    text = "| a | b |\r\n|---|---|\r\n| x | #5 |\r\n"
    assert [r.proof.quote for r in refs(text)] == ["| x | #5 |"]
    assert [r.proof.quote for r in refs("one\rtwo #5\rthree")] == ["two #5"]


def test_quote_comes_from_the_line_that_states_the_reference() -> None:
    text = "`#5` is code\nbut this is #5 for real"
    assert [r.proof.quote for r in refs(text)] == ["but this is #5 for real"]


@pytest.mark.parametrize(
    "text",
    [
        "https://e.com/" + ")" * 160_000,
        "<pre>" * 30_000,
        "<!--" * 40_000,
        "a <pre> " * 20_000,
        "http://a]" * 20_000,
        "#5 " + " ".join(f"#{n}" for n in range(10, 5000)),
    ],
)
def test_hostile_input_is_linear(text: str) -> None:
    started = time.perf_counter()
    refs(text)
    assert time.perf_counter() - started < 5


def test_bare_url_inside_raw_html_is_a_reference() -> None:
    text = "<p>see https://github.com/o/x/pull/5 [https://e.com/a] http:// </p>"
    assert targets(text) == [THEIRS, "url||https://e.com/a"]
    assert targets("an empty http:// scheme") == []


def test_quote_skips_a_longer_number_and_a_code_span() -> None:
    text = "`x` \\#5 and #50\nthen #5"
    assert [r.proof.quote for r in refs(text)] == ["`x` \\#5 and #50", "then #5"]


@pytest.mark.parametrize(
    ("text", "quoted"),
    [
        ("a `x\n#5`\n#5", "#5"),
        ('<span\ntitle="#5">\nsee #5', "see #5"),
        ('x <span\ntitle="#5">\nsee #5', "see #5"),
        ('![a](u.png "t\n#5")\nsee #5', "see #5"),
        ('[a](https://e.com/x "t\n#5")\nsee #5', "see #5"),
        ("<https://ws.slack.com/x|a\n#5>\nsee #5", "see #5"),
        ("one  \ntwo `\n` see #5", "` see #5"),
    ],
)
def test_quote_counts_newlines_hidden_in_markup(text: str, quoted: str) -> None:
    ref = next(r for r in refs(text) if r.target.id == "5")
    assert ref.proof.quote == quoted
    assert text.split("\n").index(quoted) == len(text.split("\n")) - 1


def test_footnote_url_quotes_the_line_holding_it() -> None:
    line = "[^1]: https://github.com/o/x/pull/5"
    (ref,) = refs(f"claim[^1]\n\n{line}")
    assert ref.proof.quote == line


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[^1]: #5", f"{OURS}|5"),
        ("text[^note]\n\n[^note]: ABC-1", "ticket||ABC-1"),
        ("[^1]: see\n    #5", f"{OURS}|5"),
        ("[^1]:\n\n    #5", f"{OURS}|5"),
    ],
)
def test_footnote_text_is_read(text: str, expected: str) -> None:
    assert targets(text) == [expected]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("<div><!--\n\n#5\n\n--></div>", []),
        ("<div><!--\n\n#5", []),
        ("<div><!--\n\n#5\n\n-->\n\nreal #6", [f"{OURS}|6"]),
        (
            '<p><a href="https://e.com/u">\n\n**#5**\n\n</a></p>\n\n#6',
            ["url||https://e.com/u", f"{OURS}|6"],
        ),
        (
            'x <a href="https://e.com/u">a\n\n#5</a> and #6',
            ["url||https://e.com/u", f"{OURS}|6"],
        ),
        (
            '<a href="https://e.com/u">\n#5\n\n#6\n\n<a href="https://e.com/v">v</a>',
            ["url||https://e.com/u", f"{OURS}|6", "url||https://e.com/v"],
        ),
    ],
)
def test_html_state_crosses_blank_lines(text: str, expected: list[str]) -> None:
    assert targets(text) == expected


def _repeat(unit: str, size: int = 200_000) -> str:
    return "".join(unit.format(n) for n in range(size // len(unit)))


@pytest.mark.parametrize(
    "text",
    [
        _repeat("a\n#{}\n"),
        _repeat("#{}\n"),
        _repeat("#{} "),
        _repeat("[a][{}]\n") + "\n" + _repeat("[{0}]: https://e.com/{0}\n", 20_000),
        _repeat("<b>#{}</b>\n"),
        "<div>\n" + _repeat("#{}\n"),
    ],
)
def test_many_references_stay_fast(text: str) -> None:
    started = time.perf_counter()
    refs(text[:200_000])
    # About 1 s plain; coverage tracing is several times slower, quadratic was 20 s.
    assert time.perf_counter() - started < 8


def test_parser_does_not_log_each_line(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    refs("> - a #5\n\n| b |\n|---|\n| c |")
    assert not [r for r in caplog.records if r.name.startswith("markdown_it")]


@pytest.mark.parametrize(
    "text",
    [
        "cleanup.md #3",
        "see docs/cleanup.md  #3",
        "**cleanup.md** #3",
        "`cleanup.md` #3",
        "``cleanup.md``#3",
        "(see cleanup.md) #3",
        "[the plan](docs/cleanup.md) #3",
        "<b>x</b> setup.py #3",
        "`a #3` cleanup.md #3",
    ],
)
def test_number_after_a_file_name_is_not_an_item(text: str) -> None:
    assert targets(text) == []


def test_number_after_a_file_name_leaves_later_ones() -> None:
    assert targets("cleanup.md #3, fixed by #3") == [f"{OURS}|3"]
    assert targets("cleanup.md and #3\ncleanup.md\n#4") == [f"{OURS}|3", f"{OURS}|4"]


@pytest.mark.parametrize("url", ["//[server/docs", "//[server]/docs"])
def test_a_malformed_site_link_is_skipped(url: str) -> None:
    found = extract_references(
        f"[x]({url}) and #12",
        source=SOURCE,
        field="body",
        locator="l",
        repo=REPO,
        base="https://wiki.example.com",
    )
    assert [r.target.id for r in found] == ["12"]


def plain(text: str) -> list[str]:
    found = extract_references(
        text,
        source=SOURCE,
        field="body",
        locator="l",
        repo=REPO,
        indented_code=False,
    )
    return [r.target.id for r in found]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("subject\n\n    Fixes #12", ["12"]),
        ("subject\n\n\tFixes #12\n\n    and PAY-7", ["12", "PAY-7"]),
        ("def f():\n\n    # see #12\n    x = 1", ["12"]),
        ("x = 1\n\n    # use `#5` here, or ``PAY-9``", []),
        ("x = 1\n\n    a ` b\n\n    `#5`", []),
        ("x = 1\n\n    ```\n    #5\n    ```", []),
        ("x = 1\n\n    colour = a#5 &#35; \\#6 docs/a.md#4", []),
        ("x = 1\n\n    <!-- #5 -->", []),
        # An indented fence opens nothing, so real code after it stays hidden.
        ("x\n\n    ```\n\ntext\n\n```\n#5\n```", []),
        ("```\n\n    #5\n```", []),
    ],
)
def test_indented_text_is_read_when_it_is_not_code(
    text: str, expected: list[str]
) -> None:
    assert plain(text) == expected


def test_an_indented_proof_quotes_its_own_line() -> None:
    (found,) = extract_references(
        "one\n\ntwo\n\n    a\n\n    Fixes #12",
        source=SOURCE,
        field="body",
        locator="l",
        repo=REPO,
        indented_code=False,
    )
    assert found.proof.quote == "Fixes #12"
