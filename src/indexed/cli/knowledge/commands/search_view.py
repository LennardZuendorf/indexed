"""Draw the human search view: heading, hits, excerpts and the next command."""

import json
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from indexed.core.result_identity import strip_control
from indexed.core.source_metadata import source_metadata
from indexed.protocols.reference import reference_for_chunk
from indexed.utils.provenance import chunk_parts

from ...utils.components.theme import graphics_style, locator_heading
from ...utils.console import can_encode, render_user_text
from .search_terms import excerpt_lines, query_terms, term_spans
from indexed.protocols.results import SupportingPassage

_MAX_WIDTH = 100
_NARROW = 72
_EXCERPT_ROWS = 3


@dataclass
class HitView:
    """What one row of the view says; every string is untrusted text."""

    title: str
    meta: list[str]
    relevance: float | None
    # None hides the excerpt (document views).
    passage: str | None = None
    # Only Markdown prose may have its hard wraps joined.
    prose: bool = False
    details: list[str] = field(default_factory=list)
    supporting_passages: list[SupportingPassage] = field(default_factory=list)


@dataclass(frozen=True)
class Glyphs:
    """Terminal chrome, or its ASCII stand-in without any escape codes."""

    plain: bool
    dot: str
    path: str
    gutter: str
    filled: str
    empty: str
    ellipsis: str
    dash: str

    def style(self, style: str) -> str:
        return "" if self.plain else style


def glyphs(target: Console) -> Glyphs:
    rich = (
        target.is_terminal and not target.no_color and can_encode(target, "⌜▪⌟·›│⣿⣀…–")
    )
    if rich:
        return Glyphs(False, "·", "›", "│", "⣿", "⣀", "…", "–")
    return Glyphs(True, "-", ">", "|", "#", "-", "...", "-")


def hit_reference(hit: Mapping[str, Any]) -> str | None:
    """The token ``index expand`` takes for a ranked hit, when it has one."""
    raw, _ = chunk_parts(hit["chunk"])
    return reference_for_chunk(
        hit["collection"],
        hit["doc_id"],
        hit["chunk"].get("chunkNumber"),
        raw,
        generation=hit.get("generation"),
    )


def expand_command(token: str, *, local_store: bool) -> str:
    words = ["indexed", *(["--local"] if local_store else []), "index", "expand"]
    return shlex.join([*words, token])


def source_roots(collections_path: str, names: Iterable[str]) -> dict[str, str]:
    """Each files collection's recorded root, for short relative paths."""
    roots: dict[str, str] = {}
    for name in names:
        manifest = Path(collections_path) / name / "manifest.json"
        try:
            raw = json.loads(manifest.read_text(encoding="utf-8"))
        except OSError, ValueError:
            continue
        reader = raw.get("reader") if isinstance(raw, dict) else None
        if root := source_metadata(reader)["source_path"]:
            roots[name] = root
    return roots


def relative_location(location: str, root: str | None) -> str:
    """``location`` relative to the collection source or cwd, else unchanged."""
    path = Path(location)
    if not path.is_absolute() or ".." in path.parts:
        return location
    for base in (Path(root).expanduser() if root else None, Path.cwd()):
        if base and base.is_absolute() and path != base and path.is_relative_to(base):
            return str(path.relative_to(base))
    return location


def _print_wrapped(target: Console, text: Text, indent: int, width: int) -> None:
    for part in text.wrap(target, max(1, width - indent), overflow="fold"):
        target.print(Text(" " * indent) + part)


def print_heading(target: Console, query: str, facts: list[str]) -> None:
    look = glyphs(target)
    quoted = f'"{" ".join(query.split())}"'
    detail = f" {look.dot} ".join(facts)
    if look.plain:
        line = render_user_text(f"{quoted} {look.dot} {detail}", target=target)
    else:
        line = locator_heading(quoted, target=target)
        line.append_text(
            render_user_text(f" {look.dot} {detail}", style="dim", target=target)
        )
    target.print(line)


def _excerpt(
    target: Console, hit: HitView, terms: set[str], width: int, look: Glyphs
) -> list[Text]:
    """A few rows of the passage around the first query word, literal text."""
    ellipsis = look.ellipsis
    rows: list[Text] = []
    first_match: int | None = None
    for line in excerpt_lines(hit.passage or "", prose=hit.prose):
        text = render_user_text(line, target=target)
        # Match the source line: an ASCII stream escapes the words away.
        spans = [
            tuple(len(render_user_text(line[:at], target=target).plain) for at in span)
            for span in term_spans(line, terms)
        ]
        for start, end in spans:
            text.stylize(look.style("bold"), start, end)
        position = 0
        for part in text.wrap(
            target, max(1, width - 2 * len(ellipsis) - 1), overflow="fold"
        ):
            position = text.plain.find(part.plain, position)
            end = position + len(part.plain)
            if first_match is None and spans and spans[0][0] < end:
                first_match = len(rows)
            position = end
            rows.append(part)
    start = max(0, min((first_match or 0) - 1, len(rows) - _EXCERPT_ROWS))
    window = rows[start : start + _EXCERPT_ROWS]
    if not window:
        return []
    if start:
        window[0] = Text(ellipsis) + window[0]
    if start + len(window) < len(rows):
        window[-1] = window[-1] + Text(ellipsis)
    return window


def print_hits(
    target: Console, hits: list[HitView], query: str, *, verbose: bool
) -> None:
    look = glyphs(target)
    terms = query_terms(query)
    width = min(target.width, _MAX_WIDTH)
    rank_width = len(str(len(hits)))
    indent = rank_width + 3
    spaced = any(hit.passage is not None for hit in hits) or verbose
    digits = 4 if verbose else 2
    scores: list[Text] = []
    for hit in hits:
        if hit.relevance is None:
            scores.append(Text("n/a", style=look.style("dim")))
            continue
        fill = round(8 * max(0.0, min(1.0, hit.relevance)))
        score = Text()
        score.append(f"{hit.relevance:.{digits}f} ", style=look.style("dim"))
        score.append(look.filled * fill, style=look.style(graphics_style(target)))
        score.append(look.empty * (8 - fill), style=look.style("dim"))
        scores.append(score)
    score_width = max(score.cell_len for score in scores)
    wide = width >= _NARROW
    title_width = max(1, width - indent - (score_width + 2 if wide else 0))
    for rank, (hit, score) in enumerate(zip(hits, scores), 1):
        if spaced or rank == 1:
            target.print()
        title = render_user_text(hit.title, style=look.style("bold"), target=target)
        for index, part in enumerate(title.wrap(target, title_width, overflow="fold")):
            prefix = f" {rank:>{rank_width}}  " if index == 0 else " " * indent
            line = Text(prefix) + part
            if wide and index == 0:
                # Trailing spaces from the wrap would push the score out of line.
                line.rstrip()
                gap = indent + title_width + 2 - cell_len(line.plain)
                line.append(" " * gap)
                line.append_text(score)
            target.print(line)
        if not wide:
            _print_wrapped(target, score, indent, width)
        meta = render_user_text(
            f" {look.dot} ".join(hit.meta), style=look.style("dim"), target=target
        )
        _print_wrapped(target, meta, indent, width)
        gutter = Text(f"{look.gutter} ", style=look.style("dim"))
        if hit.passage is not None:
            for row in _excerpt(target, hit, terms, width - indent - 2, look):
                target.print(Text(" " * indent) + gutter + row)
        for detail in hit.details:
            row = render_user_text(detail, style=look.style("dim"), target=target)
            _print_wrapped(target, row, indent, width)
        for passage in hit.supporting_passages:
            locator = passage["locator"]
            label = f"Supporting passage {passage['chunk']}"
            if locator["kind"] == "line_span":
                label += f" · L{locator['start_line']}{look.dash}{locator['end_line']}"
            _print_wrapped(
                target, render_user_text(label, target=target), indent, width
            )
            support = HitView("", [], None, passage=passage["text"], prose=hit.prose)
            for row in _excerpt(target, support, terms, width - indent - 2, look):
                target.print(Text(" " * indent) + gutter + row)


def rerun_flags(options: dict[str, object]) -> list[str]:
    """The options a repeated search must keep; ``None`` means not given.

    A list repeats its option once per value.
    """
    flags: list[str] = []
    for name, value in options.items():
        if value is True:
            flags.append(name)
        elif value is False:
            flags.append(name.replace("--", "--no-", 1))
        elif value is not None:
            for item in value if isinstance(value, list) else [value]:
                flags.extend([name, str(item)])
    return flags


def rerun_command(
    query: str, flags: list[str], limit: int, *, local_store: bool
) -> str:
    """The same search with a wider limit, ready to paste."""
    words = " ".join(strip_control(query).split())
    return shlex.join(
        [
            "indexed",
            *(["--local"] if local_store else []),
            "index",
            "search",
            *flags,
            "-l",
            str(limit),
            # A leading dash would be read as an option.
            *(["--"] if words.startswith("-") else []),
            words,
        ]
    )


def print_next(
    target: Console,
    command: str | None,
    more_limit: int | None,
    *,
    browse: bool = False,
    wider: str | None = None,
) -> None:
    """The next step: a copyable expand command, browsing and a wider limit.

    ``wider`` is the same search with the wider limit, ready to paste. It is
    used only when the flags do not fit beside ``command``: a bare ``-l 6`` on
    its own line reads as an argument to the command above it, and ``expand``
    takes no ``-l`` — the two lines copied together fail with
    ``No such option: -l``. A fallback line therefore names the command it
    belongs to instead of quoting the flag alone.
    """
    look = glyphs(target)
    between = f"  {look.dot}  "
    hints = ["-i to browse"] if browse else []
    if more_limit:
        hints.append(f"-l {more_limit} for more")
    hint = between.join(hints)
    # Browsing alone does not earn a Next line.
    if not command and not more_limit:
        return
    target.print()
    line = Text("Next  ", style=look.style("dim"))
    if command:
        line.append_text(render_user_text(command, target=target))
    joiner = between if command else ""
    fits = cell_len(line.plain + joiner + hint) <= min(target.width, _MAX_WIDTH)
    if hint and fits:
        line.append(joiner + hint, style=look.style("dim"))
    target.print(line, soft_wrap=True)
    if hint and not fits:
        target.print(
            _next_fallback(target, hint, between, wider, browse, look), soft_wrap=True
        )


def _next_fallback(
    target: Console,
    hint: str,
    between: str,
    wider: str | None,
    browse: bool,
    look: Glyphs,
) -> Text:
    """The wrapped half of the Next line, with a subject of its own."""
    if not wider:
        return Text("      " + hint, style=look.style("dim"))
    fallback = Text("      or ", style=look.style("dim"))
    fallback.append_text(render_user_text(wider, target=target))
    if browse:
        fallback.append(between + "-i to browse", style=look.style("dim"))
    return fallback
