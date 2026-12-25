"""What of a Jira body the link graph may read."""

import re
from typing import Any

from indexed.utils.links import only_web_target

_WIKI_LINK = re.compile(r"\[(?:[^\[\]|\n]|\[[^\[\]\n]*\])*\|([^\[\]\n]*)\]")
# A code macro, or the first brace of ``{{monospace}}``.
_CODE_HEAD = re.compile(r"\{(code|noformat)(?::[^{}\n]*)?\}|\{(?=\{)")
_NEWLINE = re.compile(r"\r\n?|\n")


def _wiki_target(link: re.Match) -> str:
    return only_web_target(link.group(1).split("|")[0].strip())


def _line_breaks(code: str) -> str:
    return " " + "".join(_NEWLINE.findall(code))


def _drop_code(text: str) -> str:
    """Blank macros and monospace, in one pass however many are left open."""
    parts: list[str] = []
    done = 0
    close = newline = -1  # the next ``}}`` and line end, looked up once each
    for head in _CODE_HEAD.finditer(text):
        start = head.start()
        if start < done:
            continue
        if macro := head[1]:
            end = text.find(f"{{{macro}}}", head.end())
            end = len(text) if end < 0 else end + len(macro) + 2
        else:
            if close < start + 2:
                close = text.find("}}", start + 2)
                close = len(text) if close < 0 else close
            if newline < start + 2:
                newline = text.find("\n", start + 2)
                newline = len(text) if newline < 0 else newline
            if close == len(text) or newline < close:
                continue
            end = close + 2
        parts += [text[done:start], _line_breaks(text[start:end])]
        done = end
    return "".join([*parts, text[done:]])


def scannable_wiki(text: str) -> str:
    """Drop code and link labels from wiki markup, keeping every line."""
    return _WIKI_LINK.sub(_wiki_target, _drop_code(text))


def drop_adf_labels(node: Any) -> Any:
    """Copy an ADF tree without the text of links that point elsewhere."""
    if isinstance(node, list):
        return [drop_adf_labels(item) for item in node]
    if not isinstance(node, dict):
        return node
    for mark in node.get("marks") or []:
        if mark.get("type") == "link":
            href = mark.get("attrs", {}).get("href") or ""
            if node.get("text") != href:
                return {"type": "text", "text": only_web_target(href)}
    return {key: drop_adf_labels(value) for key, value in node.items()}
