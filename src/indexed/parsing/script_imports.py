"""Recognize literal dependency declarations only at lexer-confirmed code tokens."""

from collections.abc import Iterator
import re

_LEXERS = {
    ".rb": "ruby",
    ".php": "php",
    ".r": "r",
    ".lua": "lua",
    ".sh": "bash",
    ".zsh": "bash",
    ".bash": "bash",
    ".ps1": "powershell",
    ".pl": "perl",
    ".pm": "perl",
    ".jl": "julia",
}

# Keep the entire argument, including spaces in quoted paths. A concatenation,
# variable or interpolated string must not turn into a shorter dependency.
_LITERAL = r"""(?P<quote>['"])(?P<value>[\w .+@/-]+)(?P=quote)"""
_END = r"(?=[ \t]*(?:$|[;#\r\n]))"
_OPEN = r"[ \t]*(?:\([ \t]*)?"
_CLOSE = r"(?:[ \t]*\))?"
_RULES = {
    "ruby": re.compile(
        r"(?:require_relative|require|load)\b" + _OPEN + _LITERAL + _CLOSE + _END
    ),
    "lua": re.compile(
        r"(?:require|dofile|loadfile)\b"
        + _OPEN
        + _LITERAL
        + _CLOSE
        + r"(?=[ \t]*(?:$|[;\r\n]|--|[.:][A-Za-z_]))"
    ),
    "php": re.compile(
        r"(?:require|include)(?:_once)?\b"
        + _OPEN
        + r"(?P<dir>__DIR__[ \t]*\.[ \t]*)?"
        + _LITERAL
        + _CLOSE
        + _END,
        re.I,
    ),
    "r": re.compile(
        r"(?:library|require|requireNamespace|source|sys\.source)\s*\(\s*(?:(?:file|package)\s*=\s*)?(?:"
        + _LITERAL
        + r"|(?P<bare>[\w.]+))\s*(?=[,)])"
    ),
    "julia": re.compile(r"include\s*\(\s*" + _LITERAL + r"\s*\)"),
    "perl": re.compile(r"require\s+" + _LITERAL + _END),
    "bash": re.compile(
        r"(?:source|\.)[ \t]+(?:" + _LITERAL + r"|(?P<bare>[\w.+@/-]+))(?=$|[ \t;\r\n])"
    ),
    "powershell": re.compile(
        r"""(?:Import-Module|using[ \t]+module|\.)[ \t]+(?:-Name[ \t]+)?(?P<quote>['"]?)(?P<value>(?:\$PSScriptRoot[\\/])?[\w./\\-]+)(?P=quote)(?=$|[ \t;\r\n])""",
        re.I,
    ),
}
_PERL = re.compile(r"(?:use|require)\s+([A-Za-z_]\w*(?:::\w+)*)(?=[;\s]|$)")
_PHP = re.compile(r"use\s+\\?([\w\\]+)(?=\s*(?:;|as\s))", re.I)
_JULIA = re.compile(r"(?:import|using)[ \t]+([\w.]+(?:[ \t]*,[ \t]*[\w.]+)*)")
_R_PACKAGE = re.compile(r"[A-Za-z][\w.]*+(?=::)")


def _targets(
    text: str, pos: int, word: str, language: str
) -> Iterator[tuple[str, int]]:
    if language == "r" and (match := _R_PACKAGE.match(text, pos)):
        yield match[0], pos
        return
    if language == "php" and (match := _PHP.match(text, pos)):
        yield match[1], match.start(1)
        return
    if language == "perl" and (match := _PERL.match(text, pos)):
        yield match[1], match.start(1)
        return
    if language == "julia" and (match := _JULIA.match(text, pos)):
        for name in match[1].split(","):
            if not name.strip().startswith("."):
                yield name.strip(), match.start(1)
        return
    match = _RULES[language].match(text, pos)
    if not match:
        return
    before = pos
    while before and text[before - 1] in " \t":
        before -= 1
    if before:
        previous = text[before - 1]
        # An argument in e.g. echo source file.sh is not a command.
        if language in {"bash", "powershell"}:
            if previous not in "\n;|&":
                return
        elif previous in ".$:@":
            return
    field = "value" if match["value"] else "bare"
    target = match[field]
    if language == "r":
        if field == "bare" and (
            word in {"source", "sys.source"} or text[match.end()] == ","
        ):
            return
    if language == "php" and match["dir"]:
        if not target.startswith("/"):
            return
        target = "." + target
    if language == "powershell":
        target = target.replace("\\", "/")
        if target.lower().startswith("$psscriptroot/"):
            if match["quote"] == "'":
                return
            target = "./" + target.split("/", 1)[1]
    if (
        word
        in {
            "require_relative",
            "dofile",
            "loadfile",
            "load",
            "include",
            "source",
            "sys.source",
            ".",
        }
        or language in {"php", "perl"}
    ) and not target.startswith((".", "/")):
        target = "./" + target
    yield target, match.start(field)


def imports(text: str, suffix: str) -> Iterator[tuple[str, int]]:
    from pygments.lexers import get_lexer_by_name
    from pygments.token import Comment, Name, Other, String

    language = _LEXERS[suffix]
    if not text.endswith("\n"):
        text += "\n"
    lexer = get_lexer_by_name(language)
    line = 0
    for pos, kind, token in lexer.get_tokens_unprocessed(text):
        if (
            kind not in Comment
            and kind not in String
            and kind not in Other
            and kind not in Name.Attribute
            and token.strip()
        ):
            for name, offset in _targets(text, pos, token, language):
                yield name, line + text.count("\n", pos, offset)
        line += token.count("\n")
