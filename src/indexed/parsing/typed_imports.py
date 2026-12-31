"""Recognize static directives at lexer-confirmed code positions."""

from collections.abc import Iterator
import re

_LEXERS = {
    ".cs": "csharp",
    ".csx": "csharp",
    ".fs": "fsharp",
    ".fsx": "fsharp",
    ".vb": "vbnet",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".scala": "scala",
    ".sc": "scala",
    ".dart": "dart",
    ".groovy": "groovy",
}
_NAME = r"[^\W\d]\w*"
_QUALIFIED = rf"{_NAME}(?:\.{_NAME})*"
# Require the whole directive. Unsupported syntax must never bind a shorter file.
_END = r"(?=[ \t]*(?:[;\r\n]|//))"
_SIMPLE = {
    "csharp": re.compile(
        rf"using\s+(?:static\s+|{_NAME}\s*=\s*)?(?:global::)?({_QUALIFIED})\s*;"
    ),
    "fsharp": re.compile(rf"open\s+(?:type\s+)?({_QUALIFIED}){_END}"),
    "swift": re.compile(
        rf"import\s+(?:(?:typealias|struct|class|enum|protocol|let|var|func)\s+)?({_QUALIFIED}){_END}"
    ),
}
_DART = re.compile(r"""(?:import|export|part)\s+(['"])([^'"$\\\r\n]+)\1(?=\s|;)""")
_LOAD = re.compile(r'#load[ \t]+@?"([^"\r\n]+)"' + _END)
_VB = re.compile(
    rf"(?:Imports|,)[ \t]*(?:{_NAME}[ \t]*=[ \t]*)?({_QUALIFIED})[ \t]*(?=[,':\r\n])",
    re.I,
)
_IDENT = rf"(?:{_NAME}|`{_NAME}`)"
_JVM = re.compile(
    rf"import\s+(?:(static)\s+)?({_IDENT}(?:\.{_IDENT})*(?:\.\*)?)(?:\.\{{([^}}]*)\}})?"
    rf"(?:[ \t]+as[ \t]+{_IDENT})?{_END}"
)
_SELECTOR = re.compile(rf"\s*({_NAME}|\*)(?:\s+(?:=>|as)\s+{_NAME})?\s*")


def _targets(text: str, pos: int, lang: str) -> Iterator[tuple[str, int]]:
    """Read the operand and preserve its own source location."""
    if lang == "vbnet":
        while m := _VB.match(text, pos):
            yield m[1], m.start(1)
            pos = m.end()
            if not text.startswith(",", pos):
                return
    elif lang in {"scala", "kotlin", "groovy"}:
        if m := _JVM.match(text, pos):
            if m[3] is not None and lang != "scala":
                return
            name = m[2].replace("`", "")
            if lang == "scala" and m[3] is not None:
                for selector in re.finditer(r"[^,]+", m[3]):
                    if selected := _SELECTOR.fullmatch(selector[0]):
                        yield (
                            name + "." + selected[1],
                            m.start(3) + selector.start() + selected.start(1),
                        )
            else:
                if lang == "groovy" and m[1]:
                    name = name.rpartition(".")[0]
                if name:
                    yield name, m.start(2)
    elif lang == "dart":
        if m := _DART.match(text, pos):
            yield m[2], m.start(2)
    elif lang in {"csharp", "fsharp"} and text[pos] == "#":
        if m := _LOAD.match(text, pos):
            yield "#load " + m[1], m.start(1)
    elif m := _SIMPLE[lang].match(text, pos):
        yield m[1], m.start(1)


def imports(text: str, suffix: str) -> Iterator[tuple[str, int]]:
    from pygments.lexers import get_lexer_by_name
    from pygments.token import Comment, String

    lang = _LEXERS[suffix]
    lexer = get_lexer_by_name(lang)
    # Some lexers only recognize a line comment if the newline is present.
    if not text.endswith("\n"):
        text += "\n"
    line = previous = 0
    for pos, kind, value in lexer.get_tokens_unprocessed(text):
        if kind in Comment or kind in String:
            continue
        if value.lower() not in {
            "using",
            "open",
            "imports",
            "import",
            "export",
            "part",
            "#",
        }:
            continue
        for name, offset in _targets(text, pos, lang):
            line += text.count("\n", previous, offset)
            previous = offset
            yield name, line
