"""Query words and excerpt lines for the human search view (display only)."""

import re
import unicodedata

# Combining marks are not `\w`, so a decomposed "é" would split its word.
_WORD = re.compile(r"(?:[^\W_]|[\u0300-\u036f])+")
# Scripts written without spaces are matched as substrings.
_UNSPACED = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_STOPWORDS = frozenset(
    "a an and are as at be been but by can do does for from has have how i in is it "
    "its of on or our that the their them then there these this to was we were what "
    "when where which who why will with would you your".split()
)
_STRUCTURED = re.compile(r"\s|[-*+]\s|[>#|]|\d+[.)]\s")
# Lines that open or close data or log records are never joined.
_DATA_START = re.compile(r"""\s*(?:[{}\[\]"<]|\d{4}-\d\d-\d\d|\d\d:\d\d)""")
_DATA_END = ("{", "}", "[", "]", ";")
_LIST_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")
# A shorter line ended on purpose, not by an editor's hard wrap.
_HARD_WRAP = 60


def _fold(word: str) -> str:
    return unicodedata.normalize("NFC", word).casefold()


def query_terms(query: str) -> set[str]:
    """The words of a query worth marking."""
    words = {_fold(match.group()) for match in _WORD.finditer(query)}
    return {
        word
        for word in words - _STOPWORDS
        if len(word) > 1 or word.isdigit() or _UNSPACED.match(word)
    }


def term_spans(text: str, terms: set[str]) -> list[tuple[int, int]]:
    """Character ranges of ``text`` that hold a query word."""
    spans = [
        match.span() for match in _WORD.finditer(text) if _fold(match.group()) in terms
    ]
    for term in terms:
        if _UNSPACED.search(term):
            spans.extend(m.span() for m in re.finditer(re.escape(term), text))
    return sorted(set(spans))


def matched_terms(text: str, terms: set[str]) -> list[str]:
    """The query words ``text`` holds, folded and sorted."""
    return sorted({_fold(text[start:end]) for start, end in term_spans(text, terms)})


def excerpt_lines(passage: str, *, prose: bool) -> list[str]:
    """The passage's non-blank lines; only hard-wrapped ``prose`` is joined again."""
    lines: list[str] = []
    previous = ""
    fenced = item = False
    for raw in passage.splitlines():
        line = raw.rstrip().expandtabs(4)
        if not line:
            previous = ""
            continue
        fence = line.lstrip().startswith(("```", "~~~"))
        listed = bool(_LIST_ITEM.match(line))
        wrapped = (
            prose
            and not (fenced or fence or listed or _DATA_START.match(line))
            and len(previous) >= _HARD_WRAP
            # Two trailing spaces are Markdown's explicit line break.
            and not previous.endswith(("  ", "\\"))
            and not previous.rstrip().endswith(_DATA_END)
            and not previous.startswith(("#", "|", "```"))
        )
        if wrapped and item:
            # Deeper indentation may be code inside the item.
            wrapped = len(line) - len(line.lstrip()) in (2, 3)
        elif wrapped:
            wrapped = not (_STRUCTURED.match(line) or previous.startswith(" "))
        if wrapped:
            lines[-1] = f"{lines[-1]} {line.lstrip()}"
        else:
            lines.append(line)
            item = listed
        previous = raw.expandtabs(4)
        fenced ^= fence
    return lines
