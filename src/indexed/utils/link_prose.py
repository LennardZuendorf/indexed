"""The prose and link targets of a Markdown body, as GitHub would show them."""

import logging
import re
from bisect import bisect_left
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from html.parser import HTMLParser
from itertools import groupby
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from markdown_it import MarkdownIt
    from markdown_it.rules_inline import StateInline
    from markdown_it.token import Token

_log = logging.getLogger(__name__)
_SCHEME = re.compile(r"\bhttps?$", re.I)
_SLACK_LINK = re.compile(r"<(https?://[^<>|\s]+)\|[^<>]*>", re.I)
_CLOSES_CODE = re.compile(r"</(?:pre|code)\s*>", re.I)
_ANCHOR_TAG = re.compile(r"<(/?)a(?=[\s/>])", re.I)
_QUOTED_OR_HREF = re.compile(r""""[^"]*"|'[^']*'|(\shref\s*=\s*['"]?\s*)""", re.I)
# GitHub shows a footnote's text; CommonMark would take it for a link target.
_FOOTNOTE = re.compile(r"(^|\r)([ \t>]{0,3})\[\^[^\[\]\s]+\]:([ \t]*(?=\r|$))?", re.M)
# Content of these is code or is never shown.
_SKIPPED_TAGS = ("pre", "code", "script", "style")


@dataclass(frozen=True)
class Piece:
    """A link target or a run of prose, with the source lines it came from."""

    value: str
    is_link: bool
    line: int
    first: int
    last: int


def url_end(text: str, start: int) -> int:
    """Return where the bare URL at ``start`` stops."""
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char.isspace() or char in '<>"`':
            return index
        if char == "[":
            depth += 1
        elif char == "]":
            # An unpaired bracket closes a link label around the URL.
            if not depth:
                return index
            depth -= 1
    return len(text)


def trim_url(url: str) -> str:
    """Drop the sentence punctuation and unpaired brackets that follow a URL."""
    spare = {
        close: url.count(close) - url.count(opener)
        for opener, close in ("()", "[]", "{}")
    }
    end = len(url)
    while end:
        last = url[end - 1]
        if spare.get(last, 0) > 0:
            spare[last] -= 1
        elif last not in ".,;:!?'*_~|":
            break
        end -= 1
    return url[:end]


def _bare_url(state: "StateInline", silent: bool) -> bool:
    """Take a bare URL whole, before emphasis or escapes can cut it apart."""
    colon = state.pos
    if not state.src.startswith("://", colon):
        return False
    scheme = _SCHEME.search(state.src, max(0, colon - 6), colon)
    if not scheme or not (silent or state.pending.endswith(scheme.group())):
        return False
    start = scheme.start()
    url = trim_url(state.src[start : url_end(state.src, start)])
    if start + len(url) <= colon + 3 or start + len(url) > state.posMax:
        return False
    if not silent:
        state.pending = state.pending[: -len(scheme.group())]
        state.push("bare_url", "", 0).content = url
    state.pos = start + len(url)
    return True


def _slack_link(state: "StateInline", silent: bool) -> bool:
    match = _SLACK_LINK.match(state.src, state.pos, state.posMax)
    if not match:
        return False
    if not silent:
        state.push("slack_url", "", 0).content = match.group(1)
    state.pos = match.end()
    return True


def _positioned(
    rule: "Callable[[StateInline, bool], bool]",
) -> "Callable[[StateInline, bool], bool]":
    """Note where each token starts: newlines inside markup leave no token."""

    def wrapped(state: "StateInline", silent: bool) -> bool:
        start, count = state.pos, len(state.tokens)
        matched = rule(state, silent)
        if matched and not silent:
            for token in state.tokens[count:]:
                # A nested rule has already set the closer position.
                token.meta.setdefault("pos", start)
                if (
                    token.type == "link_open"
                    and "label" not in token.meta
                    and state.src[start] == "["
                    and "\n" in state.src[start : state.pos]
                ):
                    # The destination may be below a multiline label.
                    pos = state.md.helpers.parseLinkLabel(state, start, True) + 2
                    while pos < state.pos and state.src[pos].isspace():
                        pos += 1
                    token.meta["pos"] = pos
        return matched

    return wrapped


@cache
def _parser() -> "MarkdownIt":
    from markdown_it import MarkdownIt

    # It logs every block rule of every line, which floods a verbose run.
    logging.getLogger("markdown_it").setLevel(logging.WARNING)
    parser = MarkdownIt("commonmark", {"html": True, "store_labels": True}).enable(
        "table"
    )
    # Escapes must stay apart from text, so that ``\#5`` is not read as ``#5``.
    parser.disable("text_join")
    parser.normalizeLink = lambda url: url
    parser.inline.ruler.before("autolink", "slack_link", _slack_link)
    parser.inline.ruler.before("link", "bare_url", _bare_url)
    ruler = parser.inline.ruler
    for name, rule in zip(ruler.get_active_rules(), ruler.getRules(""), strict=True):
        ruler.at(name, _positioned(rule))
    return parser


class _Html(HTMLParser):
    """Track anchors and code across the raw HTML tokens of one document."""

    def __init__(self) -> None:
        super().__init__()
        self.code = 0
        self.anchor = False
        self.comment = False
        self.found: list[tuple[str, bool, int]] = []

    @property
    def hidden(self) -> bool:
        return self.anchor or self.code > 0

    def read(self, markup: str) -> list[tuple[str, bool, int]]:
        """Return ``(value, is_link, line offset)`` for one chunk of HTML."""
        self.reset()
        self.found = []
        # The tag flushes trailing text; an unclosed comment swallows it.
        try:
            self.feed(f"{markup}<br>")
        except AssertionError as error:
            # Some Python versions assert on ``<![foo[``; keep what was read.
            _log.debug("HTML read stopped early: %r", error)
        self.comment = self.rawdata.startswith("<!--")
        return self.found

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self.code += 1
        elif tag == "a" and (href := dict(attrs).get("href")) is not None:
            if not self.code:
                line = self.getpos()[0] - 1
                raw = self.get_starttag_text() or ""
                if "\n" in raw:
                    for match in _QUOTED_OR_HREF.finditer(raw):
                        if match[1]:
                            line += raw.count("\n", 0, match.end())
                            break
                self.found.append((href, True, line))
            self.anchor = True

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self.code = max(0, self.code - 1)
        elif tag == "a":
            self.anchor = False

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.found.append((data, False, self.getpos()[0] - 1))


def _inline(
    content: str,
    children: list["Token"],
    html: _Html,
    first: int,
    definitions: dict[str, int],
) -> Iterator[tuple[str, bool, int]]:
    """Yield the prose and targets of one paragraph, heading or table cell."""
    breaks = [match.start() for match in re.finditer("\n", content)]
    line = run_line = 0
    in_link = 0
    run: list[str] = []
    for child in children:
        kind = child.type
        # Text left over at the end has no position and is on the last line.
        line = bisect_left(breaks, child.meta.get("pos", len(content)))
        if kind in ("text", "text_special"):
            if not in_link and not html.hidden:
                escaped = kind == "text_special" and child.content == "#"
                run_line = run_line if run else line
                run.append("\\#" if escaped else child.content)
            continue
        if run:
            yield "".join(run), False, run_line
            run = []
        if kind == "link_close":
            in_link -= 1
        elif kind == "link_open":
            # Only the target counts: the text may name another repository.
            if not in_link and not html.hidden:
                if label := child.meta.get("label"):
                    line = definitions[label] - first
                yield str(child.attrGet("href")), True, line
            in_link += 1
        elif in_link:
            continue
        elif kind in ("bare_url", "slack_url"):
            if not html.hidden:
                yield child.content, True, line
        elif kind == "html_inline":
            for value, is_link, offset in html.read(child.content):
                yield value, is_link, line + offset
    if run:
        yield "".join(run), False, run_line


def _anchor_closes_later(markups: list[str]) -> list[bool]:
    """Tell for each block whether the next anchor tag after it is ``</a>``."""
    closes = [False] * len(markups)
    following = False
    for index in range(len(markups) - 1, -1, -1):
        closes[index] = following
        if tag := _ANCHOR_TAG.search(markups[index]):
            following = bool(tag.group(1))
    return closes


def _as_list_item(match: re.Match[str]) -> str:
    # An empty item would end at a blank line and turn its indented text into code.
    filler = "" if match.group(3) is None else "."
    return f"{match.group(1)}{match.group(2)}- {filler}"


def html_prose(text: str) -> Iterator[Piece]:
    """Yield what a reader sees of a whole HTML file, which is not Markdown."""
    last = text.count("\n") + 1
    for value, is_link, line in _Html().read(text):
        yield Piece(value, is_link, line, 0, last)


def _paragraphs(block: "Token") -> Iterator[tuple["Token", list[int]]]:
    """Read an indented block as paragraphs, leaving the block rules alone."""
    line = block.map[0] if block.map else 0
    for filled, group in groupby(block.content.split("\n"), lambda s: bool(s.strip())):
        lines = list(group)
        if filled:
            # A code span cannot cross a blank line.
            token = _parser().parseInline("\n".join(lines))[0]
            yield token, [line, line + len(lines)]
        line += len(lines)


def prose(text: str, indented_code: bool = True) -> Iterator[Piece]:
    """Yield what a reader sees of ``text``, in order.

    Code blocks, code spans, HTML comments, ``<pre>``, ``<code>``, images and
    link texts are left out. Indented lines are code only if ``indented_code``.
    """
    blocks: list[tuple[Token, list[int]]] = []
    span = [0, 1]
    env: dict = {}
    for token in _parser().parse(_FOOTNOTE.sub(_as_list_item, text), env):
        span = token.map or span
        if token.type in ("inline", "html_block"):
            blocks.append((token, span))
        elif token.type == "code_block" and not indented_code:
            blocks.extend(_paragraphs(token))
    definitions = {}
    if "references" in env:
        lines = re.split(r"\r\n?|\n", text)
        for label, ref in env["references"].items():
            first, last = ref["map"]
            line = next((i for i in range(first, last) if "]:" in lines[i]), first)
            if line + 1 < last and lines[line].rstrip().endswith("]:"):
                line += 1
            definitions[label] = line
    markups = [
        token.content
        if token.type == "html_block"
        else "".join(c.content for c in token.children or [] if c.type == "html_inline")
        for token, _ in blocks
    ]
    last_close = max(
        (i for i, markup in enumerate(markups) if _CLOSES_CODE.search(markup)),
        default=-1,
    )
    anchor_closes = _anchor_closes_later(markups)
    html = _Html()
    for index, (token, (first, last)) in enumerate(blocks):
        content, closed_at = token.content, -1
        if html.comment:
            end = content.find("-->")
            if end < 0:
                continue
            html.comment = False
            closed_at = content.count("\n", 0, end)
        if token.type != "html_block":
            found = (
                item
                for item in _inline(
                    content, token.children or [], html, first, definitions
                )
                if closed_at < 0 or item[2] > closed_at
            )
        elif closed_at < 0:
            found = html.read(content)
        else:
            found = (
                (value, is_link, offset + closed_at)
                for value, is_link, offset in html.read(content[end + 3 :])
            )
        for value, is_link, offset in found:
            line = first + offset
            yield Piece(value, is_link, line, min(first, line), max(last, line + 1))
        # A tag that is never closed hides no further than its block.
        if not anchor_closes[index]:
            html.anchor = False
        if index >= last_close:
            html.code = 0
