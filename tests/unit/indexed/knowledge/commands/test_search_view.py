"""The human search view: layout, excerpt window, plain mode (cli-experience R1)."""

from __future__ import annotations

import io
import json
import shlex

import pytest
from rich.cells import cell_len
from rich.console import Console

from indexed.cli.knowledge.commands import search_render, search_view
from indexed.cli.knowledge.commands.search_terms import (
    excerpt_lines,
    query_terms,
    term_spans,
)

pytestmark = pytest.mark.unit

QUERY = "where are secrets stored"
HEADINGS = ["Workspace Selection", "Non-goals"]


def _data(
    text: str = "", *, meta=None, url="file:///src/docs/features/a.md", score=0.51
):
    text = text or "Credential relocation. Secrets stay where they are, in .env."
    meta = {"headings": HEADINGS} if meta is None else meta
    return {
        "demo": {
            "scoreKind": "cosine",
            "results": [
                {
                    "id": "features/a.md",
                    "url": url,
                    "matchedChunks": [
                        {
                            "chunkNumber": 1,
                            "score": score,
                            "content": {"indexedData": text, "metadata": meta},
                        }
                    ],
                }
            ],
        }
    }


def _console(monkeypatch, **kwargs) -> Console:
    kwargs.setdefault("width", 80)
    target = Console(record=True, file=io.StringIO(), **kwargs)
    monkeypatch.setattr(search_render, "console", target)
    return target


def _terminal(monkeypatch, width=80, **kwargs) -> Console:
    for name in ("NO_COLOR", "FORCE_COLOR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    kwargs.setdefault("color_system", "standard")
    return _console(monkeypatch, width=width, force_terminal=True, **kwargs)


def _render(target: Console, data=None, **kwargs) -> str:
    kwargs.setdefault("source_roots", {"demo": "/src/docs"})
    search_render.format_search_results(QUERY, data or _data(), **kwargs)
    return target.export_text(clear=False)


@pytest.mark.parametrize("width", [60, 80, 120])
def test_layout_at_common_widths(monkeypatch, width):
    output = _render(_terminal(monkeypatch, width), elapsed=0.42)
    lines = output.splitlines()
    flat = " ".join(output.split())

    assert lines[0].startswith("⌜▪⌟ ")
    assert f'"{QUERY}" · demo · 1 hit · 0.4s' in flat
    title = next(line for line in lines if "Workspace Selection › Non-goals" in line)
    assert title.startswith(" 1  ")
    score = next(line for line in lines if "0.51 ⣿⣿⣿⣿⣀⣀⣀⣀" in line)
    assert (score == title) is (width >= 72)
    assert "    demo · features/a.md" in lines
    assert any(line.startswith("    │ Credential relocation.") for line in lines)
    assert "Next  indexed index expand " in output
    assert "rel " not in output and "-i to browse" not in output
    # The copyable command is the only line allowed past the width.
    assert all(cell_len(line) <= width for line in lines if "expand" not in line)


def test_query_words_are_bold_on_a_terminal(monkeypatch):
    target = _terminal(monkeypatch)
    _render(target)
    styled = target.export_text(styles=True)
    assert "\x1b[1mSecrets\x1b[0m" in styled
    assert "\x1b[1mwhere\x1b[0m" not in styled


@pytest.mark.parametrize("mode", ["pipe", "no_color", "ascii"])
def test_plain_modes_keep_the_layout_without_escapes(monkeypatch, mode):
    if mode == "ascii":
        stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        target = Console(file=stream, width=80, force_terminal=True, record=True)
        monkeypatch.setattr(search_render, "console", target)
    elif mode == "no_color":
        target = _terminal(monkeypatch, no_color=True)
    else:
        target = _console(monkeypatch, force_terminal=False)
    _render(target, elapsed=0.4, capped=True)

    styled = target.export_text(styles=True)
    assert "\x1b" not in styled
    assert styled.isascii()
    assert "Workspace Selection > Non-goals" in styled
    assert "0.51 ####----" in styled
    assert "    demo - features/a.md" in styled
    assert "    | Credential relocation." in styled
    assert "-l 10" in styled


def test_limit_hint_only_when_a_cap_applied(monkeypatch):
    assert "-l 6" not in _render(_console(monkeypatch), capped=False)
    output = _render(_console(monkeypatch), limit=3, capped=True)
    # The wider search is offered as a command, never as a bare flag: the
    # expand line above it takes no -l, so a naked `-l 6 for more` underneath
    # reads as part of that command and fails when pasted.
    assert "indexed index search -l 6 'where are secrets stored'" in output
    assert "for more" not in output
    assert "top 3 per collection, more may match" in " ".join(output.split())


def test_the_wider_limit_hint_is_a_runnable_command(monkeypatch):
    """The wrapped Next line names `search`, so both lines are copyable."""
    output = _render(_console(monkeypatch, width=80), limit=3, capped=True)
    lines = output.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Next  "))
    continuation = lines[start + 1].strip()

    assert continuation.startswith("or "), continuation
    argv = shlex.split(continuation.removeprefix("or "))
    assert argv == ["indexed", "index", "search", "-l", "6", QUERY]
    # Nothing that only `search` takes may appear on the expand line itself.
    assert lines[start].startswith("Next  indexed index expand ")


def test_expand_command_keeps_local(monkeypatch):
    output = _render(_console(monkeypatch), local_store=True)
    assert "Next  indexed --local index expand iref1." in output


def test_verbose_shows_four_decimals_score_and_ids(monkeypatch):
    output = _render(_console(monkeypatch, width=120), verbose=True)
    assert "0.5100" in output
    assert "Score 0.5100 (cosine)" in output
    assert "Document features/a.md" in output
    assert "/src/docs/features/a.md" in output


@pytest.mark.parametrize("width", [60, 120])
def test_document_view_has_no_excerpt(monkeypatch, width):
    output = _render(_console(monkeypatch, width=width), show_content=False)
    assert "demo - features/a.md" in output
    assert "Credential" not in output and "index expand" not in output
    assert "1 document" in output


def test_path_falls_back_to_cwd_then_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    inside = tmp_path / "x" / "a.md"
    output = _render(_console(monkeypatch), _data(url=inside.as_uri()), source_roots={})
    assert "demo - x/a.md" in output
    output = _render(_console(monkeypatch), source_roots={})
    assert "demo - /src/docs/features/a.md" in output


def test_hostile_text_is_literal_and_control_free(monkeypatch):
    target = _terminal(monkeypatch)
    output = _render(
        target,
        _data("[red]secrets[/] \x1b[31mstay\x07", meta={"headings": ["[bold]x[/]"]}),
    )
    assert "[red]secrets[/] stay" in output
    assert "[bold]x[/]" in output
    assert "\x07" not in output


def test_excerpt_windows_around_the_first_query_word(monkeypatch):
    filler = "\n\n".join(f"Paragraph number {n} says nothing." for n in range(12))
    text = f"{filler}\n\nThe secrets live in .env.\n\n{filler}"
    output = _render(_console(monkeypatch), _data(text))
    rows = [line for line in output.splitlines() if line.startswith("    | ")]
    assert len(rows) == 3
    assert "secrets live" in rows[1]
    assert rows[0].startswith("    | ...")
    assert rows[-1].endswith("...")


def test_search_terms_ignore_stopwords_and_are_unicode_safe():
    assert query_terms("Where are the SECRETS stored?") == {"secrets", "stored"}
    assert query_terms("how to") == set()
    text = "Die STRASSE, café and 秘密の保管"
    found = [
        text[a:b] for a, b in term_spans(text, query_terms("straße cafe\u0301 秘密"))
    ]
    assert found == ["STRASSE", "café", "秘密"]


def test_hard_wrapped_prose_is_reflowed_but_structure_is_kept():
    long_line = "This sentence was hard wrapped by the author of the file at about"
    text = f"{long_line}\nninety columns.\n- item\n```\n{long_line}\nx = 1\n```"
    lines = excerpt_lines(text, prose=True)
    assert lines[0] == f"{long_line} ninety columns."
    assert lines[1:] == ["- item", "```", long_line, "x = 1", "```"]
    assert excerpt_lines(f"{long_line}\nx", prose=False) == [long_line, "x"]
    listed = f"- {long_line}\n  and on."
    assert excerpt_lines(listed, prose=True) == [f"- {long_line} and on."]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            '{"event": "request finished", "status": 200, "path": "/a/b/c/d", "n": [',
            "1]}",
        ),
        ("The configuration object that the loader reads at start looks like {", "a"),
        (
            "2026-01-02 10:00:00 INFO worker finished the job without any errors",
            "2026-01-02 next",
        ),
        (
            "A sentence that is long enough to look hard wrapped by an editor ok.",
            '"key": 1',
        ),
        (
            "A sentence that is long enough to look hard wrapped, with a break  ",
            "after",
        ),
    ],
)
def test_reflow_keeps_breaks_when_unsure(first, second):
    assert excerpt_lines(f"{first}\n{second}", prose=True) == [first.rstrip(), second]


@pytest.mark.parametrize(
    ("name", "joined"),
    [
        ("a.md", True),
        ("a.txt", False),
        ("app.log", False),
        ("d.json", False),
        ("PAGE-1", False),
    ],
)
def test_only_markdown_documents_are_reflowed(monkeypatch, name, joined):
    first = "This line is long enough to look as if an editor hard wrapped it"
    data = _data(f"{first}\nsecrets", meta={}, url=f"file:///src/docs/{name}")
    data["demo"]["results"][0]["id"] = name
    output = _render(_console(monkeypatch, width=100), data)
    assert (f"    | {first} secrets" in output) is joined
    assert ("    | secrets" in output.splitlines()) is not joined


def _excerpt_rows(output: str, gutter: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith(f"    {gutter} ")]


@pytest.mark.parametrize("width", [60, 61, 62, 63])
def test_window_keeps_a_cjk_word_split_at_a_fold(monkeypatch, width):
    # No spaces, so the word can straddle two rows.
    text = "\n".join(["無" * 200, "無" * 101 + "秘密保管" + "無" * 200])
    target = _terminal(monkeypatch, width)
    search_render.format_search_results(
        "秘密保管", _data(text, meta={}), source_roots={}
    )
    rows = _excerpt_rows(target.export_text(), "│")
    joined = "".join(row[6:].strip("…") for row in rows)
    assert "秘密保管" in joined


def test_window_finds_a_non_ascii_word_on_an_ascii_stream(monkeypatch):
    filler = "\n".join(f"line {n}" for n in range(10))
    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    target = Console(file=stream, width=80, record=True)
    monkeypatch.setattr(search_render, "console", target)
    search_render.format_search_results(
        "café", _data(f"{filler}\nthe café is here\n{filler}", meta={})
    )
    assert "    | the caf\\xe9 is here" in target.export_text()


@pytest.mark.parametrize("heading", ["Re\x1b[31mlease notes", "Release\u200b notes"])
def test_repeated_heading_is_dropped_after_control_stripping(monkeypatch, heading):
    data = _data(f"## {heading}\nBody secrets.", meta={"headings": [heading]})
    output = _render(_console(monkeypatch), data)
    assert output.count("Release notes") == 1
    assert "    | Body secrets." in output


@pytest.mark.parametrize("show_content", [False, True])
def test_capped_footer_without_expand_is_a_full_command(monkeypatch, show_content):
    data = _data()
    if show_content:
        del data["demo"]["results"][0]["matchedChunks"][0]["chunkNumber"]
    output = _render(
        _console(monkeypatch),
        data,
        show_content=show_content,
        limit=3,
        capped=True,
        local_store=True,
    )
    view = "" if show_content else " --compact"
    command = f"indexed --local index search{view} -l 6 'where are secrets stored'"
    assert f"Next  {command}\n" in output
    assert "for more" not in output


def test_rerun_command_keeps_options_and_guards_a_dash_query():
    flags = search_view.rerun_flags(
        {
            "-c": "my docs",
            "--no-content": True,
            "--freshness": None,
            "--rerank": False,
            "--min-relevance": 0.2,
        }
    )
    command = search_view.rerun_command("-x\x07 y", flags, 4, local_store=False)
    assert command == (
        "indexed index search -c 'my docs' --no-content --no-rerank "
        "--min-relevance 0.2 -l 4 -- '-x y'"
    )


def test_source_roots_reads_the_manifest_reader(tmp_path):
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "manifest.json").write_text(
        json.dumps({"reader": {"type": "localFiles", "basePath": "/src/docs"}})
    )
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "manifest.json").write_text("[")
    roots = search_view.source_roots(str(tmp_path), ["demo", "broken", "absent"])
    assert roots == {"demo": "/src/docs"}
