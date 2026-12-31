"""Static directives in Objective-C, MATLAB, Fortran, Solidity and GDScript."""

from collections.abc import Iterator
import re

_OBJC = re.compile(
    r"(?m)^\s*(?:#\s*(?:import|include)\b|@(?:import|interface|implementation|class)\b)"
)
# Token, operand expression and a marker for distinguishing names from paths.
_RULES = {
    "objective-c": {
        "#": (r'#\s*(?:import|include)\s*("[^"\n]+"|<[^>\n]+>)', ""),
        "@import": (r"@import\s+([\w.]+)\s*;", "@"),
    },
    "matlab": {
        "import": (r"import[ \t]+([a-zA-Z_]\w*(?:\.\w+)*(?:\.\*)?)(?=\s|;|$)", ""),
        "run": (r"""run\s*\(\s*(?P<q>['"])(?P<path>[\w .+/-]+)(?P=q)\s*\)""", "run "),
    },
    "fortran": {
        "use": (
            r"(?i)use\b\s*(?:,\s*(?:non_)?intrinsic\s*)?(?:::\s*)?([a-z]\w*)\b",
            "",
        ),
        "include": (
            r"""(?i)include\s*(?P<q>['"])(?P<path>[\w .+/-]+)(?P=q)""",
            "include ",
        ),
    },
    "solidity": {
        "import": (
            r"""import\s+(?:(?:\{[\w,\s]+\}|\*\s+as\s+\w+)\s+from\s+)?(?P<q>['"])(?P<path>[\w@./+-]+)(?P=q)(?:\s+as\s+\w+)?\s*;""",
            "",
        ),
    },
    "gdscript": {
        key: (
            r"""(?:preload|load)\s*\(\s*(?P<q>['"])(?P<path>res://[\w .+/-]+)(?P=q)\s*\)""",
            "",
        )
        for key in ("preload", "load")
    },
}


def imports(text: str, suffix: str) -> Iterator[tuple[str, int]]:
    from pygments.lexers import get_lexer_by_name
    from pygments.token import Comment, String

    if suffix in {".m", ".mm"}:
        language = "objective-c" if suffix == ".mm" or _OBJC.search(text) else "matlab"
    else:
        language = {".sol": "solidity", ".gd": "gdscript"}.get(suffix, "fortran")
    if suffix in {".f", ".for"}:
        # Fixed-form Fortran comments start in column one.
        text = re.sub(r"(?m)^[cC*].*", "", text)
    if not text.endswith("\n"):
        text += "\n"
    lexer = get_lexer_by_name(language)
    line = 0
    for pos, kind, token in lexer.get_tokens_unprocessed(text):
        row = line
        line += token.count("\n")
        if kind in String or (kind in Comment and kind not in Comment.Preproc):
            continue
        key = token.strip().lower() if language == "fortran" else token
        if rule := _RULES[language].get(key):
            if key in {"load", "preload", "run"}:
                before = pos
                while before and text[before - 1] in " \t":
                    before -= 1
                if before and text[before - 1] == ".":
                    continue
            pattern, prefix = rule
            if m := re.compile(pattern).match(text, pos):
                target = m[m.lastindex or 1]
                if key == "use":
                    target = target.lower()
                yield (
                    prefix + target,
                    row + text.count("\n", pos, m.start(m.lastindex or 1)),
                )
