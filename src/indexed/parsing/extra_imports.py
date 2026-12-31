"""Static file directives and JS/TS script blocks embedded in web components."""

from collections.abc import Iterator
from html.parser import HTMLParser
import re

_COMPONENTS = {".vue", ".svelte", ".astro"}


def _directive(syntax: str, comments: str) -> re.Pattern[str]:
    # Consume comments and quoted literals before looking inside them. Only
    # a directive at its own position may capture a target.
    literal = r""""(?:\\.|[^"\\])*+(?:"|\Z)|'(?:\\.|[^'\\])*+(?:'|\Z)"""
    return re.compile(f"{syntax}|{comments}|{literal}", re.MULTILINE)


_STRING = r"""(?P<quote>["'])(?P<target>[^"'\\\r\n]+)(?P=quote)"""
_C = r"/\*(?s:.*?)(?:\*/|\Z)|//.*"
_QUOTED = r"""(?:"[^"\\\n\r]++"|'[^'\\\n\r]++')"""
_STYLE_FILE = r"(?P<files>" + _QUOTED + r"(?:\s*,\s*" + _QUOTED + r")*+)(?!\s*\+)"
_STYLE_URL = r"(?i:url)\(\s*(?:" + _STRING + r"|(?P<url>[^\s()'\"]+))\s*\)"
_STYLE = r"(?:" + _STYLE_URL + "|" + _STYLE_FILE + ")"
_CSS = _directive(r"(?i:@import)\s*" + _STYLE, _C)
_SASS = _directive(r"(?i:@(?:import|use|forward))\s*" + _STYLE, _C)
_LESS = _directive(r"(?i:@import)\s*(?:\([\w, ]+\)\s*)?" + _STYLE, _C)
_GRAPHQL = _directive(
    r"^[ \t]*#[ \t]*import[ \t]+(?:[\w, *]+?[ \t]+from[ \t]+)?" + _STRING,
    r'"""(?s:.*?)(?:"""|\Z)|#.*',
)
_ELIXIR = _directive(
    r"^[ \t]*(?:alias|import|require|use)\s+(?P<target>[A-Z]\w*(?:\.[A-Z]\w*)*)(?=[\s,;]|\Z)",
    r'"""(?s:.*?)(?:"""|\Z)|#.*',
)
_ERLANG = _directive(
    r"^[ \t]*-(?:include(?:_lib)?\s*\(\s*"
    + _STRING
    + r"\s*\)\s*\.|import\s*\(\s*(?P<file>[a-z][\w@]*)\s*,)",
    r"%.*",
)
_RULES = {
    ".css": _CSS,
    ".scss": _SASS,
    ".sass": _SASS,
    ".less": _LESS,
    **dict.fromkeys((".graphql", ".gql"), _GRAPHQL),
    **dict.fromkeys((".ex", ".exs"), _ELIXIR),
    **dict.fromkeys((".erl", ".hrl"), _ERLANG),
    ".proto": _directive(r"\bimport\s+(?:(?:public|weak)\s+)?" + _STRING + r"\s*;", _C),
    ".zig": _directive(r"@import\s*\(\s*" + _STRING + r"\s*\)", r"//.*|\\\\.*"),
    ".hs": _directive(
        r"^[ \t]*import\s+(?:safe\s+)?(?:qualified\s+)?"
        r'(?:"[^"\n]+"\s+)?(?P<target>[A-Z][\w\']*(?:\.[A-Z][\w\']*)*)(?![\w.])',
        # A trailing prime belongs to the identifier, as in foldl'.
        r"--.*|\{-(?s:.*?)(?:-\}|\Z)|(?<=\w)'+",
    ),
    ".sql": _directive(
        r"^[ \t]*(?i:source|\.read|\\ir?)[ \t]+(?:"
        + _STRING
        + r"|(?P<file>[\w./+-]+))[ \t]*;?[ \t]*\r?$",
        r"--.*|/\*(?s:.*?)(?:\*/|\Z)|"
        r"(?<![\w$])(?P<tag>\$(?:[^\W\d]\w*)?\$)(?s:.*?)(?:(?P=tag)|\Z)",
    ),
}


def _script(code: str, language: str, offset: int) -> Iterator[tuple[str, int]]:
    from tree_sitter import Parser
    from .code_chunker import _get_language
    from .web_imports import for_tree

    lang = "typescript" if language in {"ts", "tsx", "typescript"} else "javascript"
    grammar = "tsx" if language == "tsx" else lang
    tree = Parser(_get_language(lang, grammar)).parse(code.encode())
    collect = for_tree(tree.root_node)
    pending = [tree.root_node]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.named_children))
        for name, row in collect(node):
            yield name, offset + row


class _Component(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.language = ""
        self.facts: list[tuple[str, int]] = []

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        values = dict(attrs)
        if values.get("type") not in {
            None,
            "module",
            "text/javascript",
            "application/javascript",
        }:
            return
        language = values.get("lang") or "js"
        if language not in {"ts", "tsx", "typescript", "js", "jsx", "javascript"}:
            return
        if src := values.get("src"):
            if src.startswith(("./", "../")):
                tag_text = self.get_starttag_text() or ""
                row = self.getpos()[0] - 1 + tag_text.partition(src)[0].count("\n")
                self.facts.append((src, row))
            return
        self.language = language

    def handle_endtag(self, tag):
        if tag == "script":
            self.language = ""

    def handle_data(self, data):
        if self.language:
            self.facts.extend(_script(data, self.language, self.getpos()[0] - 1))


def imports(text: str, suffix: str) -> Iterator[tuple[str, int]]:
    if suffix in _COMPONENTS:
        if suffix == ".astro" and (
            front := re.match(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", text, re.S | re.M)
        ):
            yield from _script(front[1], "ts", 1)
            text = "\n" * front[0].count("\n") + text[front.end() :]
        parser = _Component()
        parser.feed(text)
        parser.close()
        yield from parser.facts
        return

    row = previous = 0
    for match in _RULES[suffix].finditer(text):
        if match.lastgroup == "files":
            for item in re.finditer(_QUOTED, match["files"]):
                name = item[0][1:-1]
                if _literal(name):
                    start = match.start("files") + item.start()
                    row += text.count("\n", previous, start)
                    previous = start
                    yield name, row
        elif match.lastgroup in {"target", "url", "file"} and _literal(
            match[match.lastgroup]
        ):
            start = match.start(match.lastgroup)
            row += text.count("\n", previous, start)
            previous = start
            yield match[match.lastgroup], row


def _literal(name: str) -> bool:
    return not any(
        c in name for c in ("$", "{", "}", "://", "\\")
    ) and not name.startswith(("//", "data:"))
