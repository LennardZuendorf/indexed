"""Splice one MCP server entry into a host config without touching the rest.

The installer writes into files a human also edits, so every format here obeys
the same contract:

* **Read, then edit.** The document is parsed first; an unreadable file is a
  refusal with a path and a reason, never a rewrite.
* **Splice text, never re-serialise** — except for plain JSON, where a round
  trip is exactly what the host itself does and there is nothing to lose. JSONC
  and YAML keep comments, and the user's comments are the reason.
* **Check the result.** After every edit the new text is parsed again and
  compared with the document we meant to produce, so a mis-computed offset can
  only make the command stop, never drop somebody else's setting.
* **Removal takes one entry.** The key path we own disappears; empty containers
  we emptied go with it, nothing else does.

TOML is deliberately absent: `codex` is the only TOML host and its writer
(`install_codex.merge_server_block`) is byte-exact in ways a generic editor
would lose — comments, CRLF, a missing final newline.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

SUPPORTED = ("json", "jsonc", "yaml")


class FormatError(ValueError):
    """An unreadable or unsafe-to-edit config, kept in parts for the caller."""

    def __init__(self, path: Path, headline: str, reason: str) -> None:
        super().__init__(f"{path} {headline}: {reason}")
        self.path = path
        self.headline = headline
        self.reason = reason


# --------------------------------------------------------------------------- #
# A key path
# --------------------------------------------------------------------------- #
def _get_in(document: Any, path: tuple[str, ...]) -> Any:
    node = document
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _drop_empty(document: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
    """Remove `path`, then every parent it left empty (deepest first)."""

    def prune(node: Any, remaining: tuple[str, ...]) -> Any:
        if not remaining:
            return node
        if not isinstance(node, dict) or remaining[0] not in node:
            return node
        head, tail = remaining[0], remaining[1:]
        if tail:
            node[head] = prune(node[head], tail)
            if node[head] == {}:
                del node[head]
        else:
            del node[head]
        return node

    return prune(document, path)


def entry_of(document: dict[str, Any], path: tuple[str, ...]) -> Any:
    """The value at `path`, or None when any level is missing."""
    return _get_in(document, path)


# --------------------------------------------------------------------------- #
# JSON — the host's own round trip is safe here
# --------------------------------------------------------------------------- #
def _read_json(text: str, file: Path) -> dict[str, Any]:
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise FormatError(
            file,
            "is not valid JSON",
            f"{exc.msg} (line {exc.lineno}, column {exc.colno})",
        ) from exc
    if not isinstance(data, dict):
        raise FormatError(
            file,
            "does not hold a JSON object",
            f"the top-level value is a {type(data).__name__}",
        )
    return data


def _set_in(document: dict[str, Any], path: tuple[str, ...], value: Any) -> dict:
    if not path:  # pragma: no cover - descriptors always name a key
        raise ValueError("an empty key path has nowhere to write")
    node = document
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[path[-1]] = value
    return document


def _dump_json(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2) + "\n"


def _merge_json(text: str, path: tuple[str, ...], entry: Any, file: Path) -> str:
    return _dump_json(_set_in(_read_json(text, file), path, entry))


def _remove_json(text: str, path: tuple[str, ...], file: Path) -> str:
    return _dump_json(_drop_empty(_read_json(text, file), path))


# --------------------------------------------------------------------------- #
# JSONC — spliced through OpenCode's scanner, so comments and layout survive
# --------------------------------------------------------------------------- #
def _jsonc() -> Any:
    """The JSONC scanner/splicer, imported where it is used.

    It is the one already in this package (written for `opencode`): a single
    offset-recording scan plus insert/replace/delete that put back exactly the
    bytes they took. Reusing it is the point — a second JSONC editor is how the
    nine hosts would drift apart.
    """
    from indexed.cli import install_opencode

    return install_opencode


def _scan(text: str, file: Path) -> Any:
    jsonc = _jsonc()
    try:
        document = jsonc.scan_jsonc(text)
    except jsonc._JsoncSyntaxError as exc:
        raise FormatError(file, "is not valid JSON", str(exc)) from exc
    if () not in document.objects:
        raise FormatError(
            file, "does not hold a JSON object", "the top-level value is not an object"
        )
    return document


def _member(document: Any, object_path: tuple[str, ...], key: str) -> bool:
    obj = document.objects.get(object_path)
    return obj is not None and any(member.key == key for member in obj.members)


def _merge_jsonc(text: str, path: tuple[str, ...], entry: Any, file: Path) -> str:
    """Insert or replace `path`, creating the containers it needs.

    Walking down to the deepest object that already exists means a file with
    only `mcp` in it gains `mcp.servers.indexed` at the right indent, and a file
    with neither gains the whole chain at the top level — without one byte
    outside the inserted text moving.
    """
    jsonc = _jsonc()
    base = text if text.strip() else "{}"
    document = _scan(base, file)
    value: Any = entry
    key = path[-1]
    depth = len(path) - 1
    while True:
        container = path[:depth]
        obj = document.objects.get(container)
        if obj is not None:
            if _member(document, container, key):
                updated = jsonc.update_member(base, container, key, value)
            else:
                updated = jsonc.insert_member(base, document, container, key, value)
            break
        if depth == 0:  # pragma: no cover - the root object always exists
            raise FormatError(file, "could not be edited safely", "no top-level object")
        value = {key: value}
        key = path[depth - 1]
        depth -= 1
    if not text.strip() and not updated.rstrip().endswith("}"):
        updated += jsonc.line_ending(updated)
    jsonc.guard_edit(text, updated, [path], file)
    return updated


def _ensure_final_newline(text: str, updated: str) -> str:
    """Give a file we created the same trailing newline every other write has."""
    if text.strip():
        return updated
    return updated if updated.endswith(("\n", "\r")) else updated + "\n"


def _remove_jsonc(text: str, path: tuple[str, ...], file: Path) -> str:
    jsonc = _jsonc()
    document = _scan(text, file)
    container = path[:-1]
    if container not in document.objects or not _member(document, container, path[-1]):
        return text
    updated = jsonc.delete_member(text, document, container, path[-1])
    allowed: list[tuple[str, ...]] = [path]
    # Prune the containers this removal emptied, deepest first, and only when
    # they hold nothing but whitespace: a comment inside one is the user's text.
    for depth in range(len(container), 0, -1):
        prefix = container[:depth]
        rescanned = _scan(updated, file)
        obj = rescanned.objects.get(prefix)
        if obj is None:
            continue
        body = updated[obj.start + 1 : obj.end - 1]
        if not obj.members and not body.strip():
            parent = prefix[:-1]
            key = prefix[-1]
            if _member(rescanned, parent, key):
                updated = jsonc.delete_member(updated, rescanned, parent, key)
                allowed.append(prefix)
    jsonc.guard_edit(text, updated, allowed, file)
    return updated


# --- One element of a JSONC array ----------------------------------------- #
# Replacing the whole array would drop the comments between the user's items.
_SAME_LINE = re.compile(r"(?:[ \t]*/\*[^\r\n]*?\*/)*(?:[ \t]*//[^\r\n]*)?")


def _elements(
    text: str, path: tuple[str, ...], file: Path
) -> tuple[int, int, list[tuple[int, int, Optional[int]]]]:
    """The array's offsets, and (start, end, comma after) of each element."""
    member = next(
        m for m in _scan(text, file).objects[path[:-1]].members if m.key == path[-1]
    )
    scanner = _jsonc()._JsoncScanner(text)
    scanner.index = member.value_start + 1
    spans: list[tuple[int, int, Optional[int]]] = []
    while True:
        scanner._skip_trivia()
        if scanner._peek() == "]":
            return member.value_start, member.value_end, spans
        start = scanner.index
        scanner._scan_value((str(len(spans)),))
        end = scanner.index
        scanner._skip_trivia()
        comma = scanner.index if scanner._peek() == "," else None
        scanner.index += comma is not None
        spans.append((start, end, comma))


def _render(text: str, value: Any, indent: str) -> str:
    jsonc = _jsonc()
    unit, eol = jsonc.indent_unit(text), jsonc.line_ending(text)
    return jsonc.render_value(value, indent, unit, eol)


def _checked(
    text: str,
    updated: str,
    path: tuple[str, ...],
    change: Callable[[list[Any]], None],
    file: Path,
) -> str:
    """`updated`, once it parses to `text` with only `change` made to the array."""
    expected = read("jsonc", text, file)
    node: Any = expected
    for key in path:
        node = node[int(key[1:-1])] if isinstance(node, list) else node[key]
    change(node)
    if read("jsonc", updated, file) != expected:
        raise FormatError(file, "could not be edited safely", "edit it by hand")
    return updated


def array_is_blank(text: str, path: tuple[str, ...], file: Path) -> bool:
    """True when the array holds neither an element nor a comment."""
    start, end, _ = _elements(text, path, file)
    return not text[start + 1 : end - 1].strip()


def append_element(text: str, path: tuple[str, ...], value: Any, file: Path) -> str:
    jsonc = _jsonc()
    start, end, spans = _elements(text, path, file)
    eol = jsonc.line_ending(text)
    inline = "\n" not in text[start:end]
    if not spans:
        if inline:
            at, addition = end - 1, json.dumps(value)
        else:
            indent = jsonc._line_indent_at(text, start) + jsonc.indent_unit(text)
            at = text.rfind(eol, start, end)
            addition = eol + indent + _render(text, value, indent)
        updated = text[:at] + addition + text[at:]
    else:
        first, last, comma = spans[-1]
        if inline:
            updated = text[:last] + ", " + json.dumps(value) + text[last:]
        else:
            indent = jsonc._line_indent_at(text, first)
            line = eol + indent + _render(text, value, indent)
            after = last if comma is None else comma + 1
            match = _SAME_LINE.match(text, after)
            at = match.end() if match else after
            if comma is None:
                updated = text[:last] + "," + text[last:at] + line + text[at:]
            else:
                updated = text[:at] + line + "," + text[at:]
    return _checked(text, updated, path, lambda items: items.append(value), file)


def replace_element(
    text: str, path: tuple[str, ...], index: int, value: Any, file: Path
) -> str:
    start, end, _ = _elements(text, path, file)[2][index]
    indent = _jsonc()._line_indent_at(text, start)
    updated = text[:start] + _render(text, value, indent) + text[end:]

    def change(items: list[Any]) -> None:
        items[index] = value

    return _checked(text, updated, path, change, file)


def delete_element(text: str, path: tuple[str, ...], index: int, file: Path) -> str:
    """`text` without one element: exactly what `append_element` added."""
    spans = _elements(text, path, file)[2]
    start, end, comma = spans[index]
    before = spans[index - 1][2] if index else None
    head = text[:start].rstrip(" \t")
    if head.endswith("\n"):
        line = len(head) - (2 if head.endswith("\r\n") else 1)
        if comma is not None:
            updated = text[:line] + text[comma + 1 :]
        elif before is not None:
            updated = text[:before] + text[before + 1 : line] + text[end:]
        else:
            updated = text[:line] + text[end:]
    elif before is not None and (comma is None or index == len(spans) - 1):
        updated = text[:before] + text[end:]
    elif comma is not None:
        updated = text[:start] + text[comma + 1 :].lstrip(" \t")
    else:
        updated = text[:start] + text[end:]

    def change(items: list[Any]) -> None:
        del items[index]

    return _checked(text, updated, path, change, file)


# --------------------------------------------------------------------------- #
# YAML — the block is rewritten, the file around it is not
# --------------------------------------------------------------------------- #
def _yaml() -> Any:
    """PyYAML, imported where it is used (it is a connector dependency too)."""
    import yaml

    return yaml


def _read_yaml(text: str, file: Path) -> dict[str, Any]:
    if not text.strip():
        return {}
    try:
        data = _yaml().safe_load(text)
    except _yaml().YAMLError as exc:
        raise FormatError(file, "is not valid YAML", str(exc)) from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise FormatError(
            file,
            "does not hold a YAML mapping",
            f"the top-level value is a {type(data).__name__}",
        )
    return data


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_noise(line: str) -> bool:
    """A blank or comment-only line: it belongs to whatever comes next."""
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def _block_bounds(
    lines: list[str],
    key: str,
    indent: int,
    *,
    start: int = 0,
    stop: Optional[int] = None,
) -> Optional[tuple[int, int]]:
    """`(first, end)` line indices of the `key:` block at `indent`, or None.

    `end` is exclusive and stops after the block's last content line, so a
    comment above the *next* key stays attached to it.
    """
    end_of_scan = len(lines) if stop is None else stop
    first = None
    end = end_of_scan
    for index in range(start, end_of_scan):
        line = lines[index]
        if _is_noise(line):
            continue
        if _indent_of(line) == indent and line.strip().startswith(key + ":"):
            if first is None:
                first = index
            continue
        if first is not None and _indent_of(line) <= indent:
            end = index
            break
    if first is None:
        return None
    while end > first + 1 and _is_noise(lines[end - 1]):
        end -= 1
    return first, end


def _yaml_scalar(value: Any) -> str:
    """A string as a YAML double-quoted scalar (JSON quoting is a valid subset)."""
    return json.dumps(str(value), ensure_ascii=False)


def _render_yaml_entry(entry: dict[str, Any], indent: int) -> list[str]:
    pad = " " * indent
    lines: list[str] = []
    for key, value in entry.items():
        if key == "env" and isinstance(value, dict) and value:
            lines.append(f"{pad}env:")
            for name in sorted(value):
                lines.append(f"{pad}  {name}: {_yaml_scalar(value[name])}")
        else:
            # JSON is a valid YAML flow value, whatever the user's key holds.
            lines.append(f"{pad}{key}: {json.dumps(value, ensure_ascii=False)}")
    return lines


def _update_yaml(
    lines: list[str],
    bounds: tuple[int, int],
    old: dict[str, Any],
    new: dict[str, Any],
) -> list[str]:
    """Rewrite only the keys that differ inside one block, keeping the rest."""
    first, end = bounds
    indent = next(_indent_of(x) for x in lines[first + 1 : end] if not _is_noise(x))
    for name, value in new.items():
        if name in old and old[name] == value:
            continue
        found = _block_bounds(lines, name, indent, start=first + 1, stop=end)
        length = len(lines)
        if found is None:
            lines = (
                lines[:end] + _render_yaml_entry({name: value}, indent) + lines[end:]
            )
        elif (
            isinstance(value, dict)
            and isinstance(old.get(name), dict)
            and lines[found[0]].split("#")[0].rstrip().endswith(":")
        ):
            lines = _update_yaml(lines, found, old[name], value)
        else:
            start, stop = found
            # `- ` items may sit at the key's own indent.
            while stop < end and (
                lines[stop].lstrip().startswith("- ")
                and _indent_of(lines[stop]) == indent
            ):
                stop += 1
            rendered = _render_yaml_entry({name: value}, indent)
            lines = lines[:start] + rendered + lines[stop:]
        end += len(lines) - length
    return lines


def _merge_yaml(text: str, path: tuple[str, ...], entry: Any, file: Path) -> str:
    """Set `path` to `entry`, creating the parent block when the file lacks it."""
    if len(path) != 2:  # pragma: no cover - every descriptor names two levels
        raise ValueError("the YAML writer handles one parent block and one key")
    parent_key, key = path
    before = _read_yaml(text, file)
    lines = text.splitlines()
    eol = "\r\n" if "\r\n" in text else "\n"
    rendered = [f"  {key}:"] + _render_yaml_entry(entry, 4)

    bounds = _block_bounds(lines, parent_key, 0)
    if bounds is None:
        block = [f"{parent_key}:"] + rendered
        body = "" if not text.strip() else text.rstrip("\r\n") + eol * 2
        updated = body + eol.join(block) + eol
    else:
        first, end = bounds
        child = _block_bounds(lines, key, 2, start=first + 1, stop=end)
        old = entry_of(before, path)
        if (
            child is not None
            and isinstance(old, dict)
            and old.keys() <= entry.keys()
            and lines[child[0]].split("#")[0].rstrip().endswith(":")
        ):
            updated_lines = _update_yaml(lines, child, old, entry)
        elif child is None:
            # Append after the parent's last child, keeping its trailing blank
            # lines and comments where they are.
            updated_lines = lines[:end] + rendered + lines[end:]
        else:
            child_first, child_end = child
            updated_lines = lines[:child_first] + rendered + lines[child_end:]
        updated = eol.join(updated_lines) + (eol if text.endswith(("\n", "\r")) else "")

    expected = json.loads(json.dumps(before))
    node = expected
    for level in path[:-1]:
        if not isinstance(node.get(level), dict):
            node[level] = {}
        node = node[level]
    node[path[-1]] = entry
    after = _read_yaml(updated, file)
    if after != expected:
        raise FormatError(
            file,
            "could not be edited safely",
            "the edit would not produce the expected document",
        )
    return updated


def _remove_yaml(text: str, path: tuple[str, ...], file: Path) -> str:
    if len(path) != 2:  # pragma: no cover - every descriptor names two levels
        raise ValueError("the YAML writer handles one parent block and one key")
    parent_key, key = path
    before = _read_yaml(text, file)
    if not isinstance(before.get(parent_key), dict) or key not in before[parent_key]:
        return text
    lines = text.splitlines()
    eol = "\r\n" if "\r\n" in text else "\n"
    bounds = _block_bounds(lines, parent_key, 0)
    if bounds is None:  # pragma: no cover - `before` said the key is there
        return text
    first, end = bounds
    child = _block_bounds(lines, key, 2, start=first + 1, stop=end)
    if child is None:  # pragma: no cover - `before` said the key is there
        return text
    child_first, child_end = child
    updated_lines = lines[:child_first] + lines[child_end:]
    if not any(
        lines[i].strip()
        for i in range(first + 1, end)
        if i not in range(child_first, child_end)
    ):
        # The parent block held nothing but our entry: take the empty shell back.
        parent_end = end
        updated_lines = lines[:first] + lines[parent_end:]
    updated = eol.join(updated_lines)
    if text.endswith(("\n", "\r")) and updated:
        updated += eol
    if not updated.strip():  # pragma: no cover - a comment-only file stays
        return ""
    expected = json.loads(json.dumps(before))
    del expected[parent_key][key]
    if not expected[parent_key]:
        del expected[parent_key]
    if _read_yaml(updated, file) != expected:
        raise FormatError(
            file,
            "could not be edited safely",
            "the removal would not produce the expected document",
        )
    return updated


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def drop_hook(
    text: str,
    key: tuple[str, ...],
    index: int,
    group: Any,
    positions: list[int],
    file: Path,
) -> str:
    """Remove our hooks from a group, and the group when that held nothing else."""
    if len(positions) == len(group["hooks"]):
        return delete_element(text, key, index, file)
    for position in reversed(positions):
        text = delete_element(text, key + (f"[{index}]", "hooks"), position, file)
    return text


def read(config_format: str, text: str, file: Path) -> dict[str, Any]:
    """Parse an existing config into data (an empty document when absent)."""
    if config_format == "json":
        return _read_json(text, file)
    if config_format == "jsonc":
        jsonc = _jsonc()
        if not text.strip():
            return {}
        try:
            data = json.loads(jsonc.strip_jsonc(text))
        except json.JSONDecodeError as exc:
            raise FormatError(file, "is not valid JSON", str(exc)) from exc
        if not isinstance(data, dict):
            raise FormatError(
                file,
                "does not hold a JSON object",
                f"the top-level value is a {type(data).__name__}",
            )
        return data
    if config_format == "yaml":
        return _read_yaml(text, file)
    raise ValueError(f"{config_format} has no generic reader")


def merge(
    config_format: str, text: str, path: tuple[str, ...], entry: Any, file: Path
) -> str:
    """`text` with `path` set to `entry`, everything else preserved."""
    node: Any = read(config_format, text, file)
    for depth, key in enumerate(path[:-1], 1):
        node = node.get(key)
        if node is None:
            break
        if not isinstance(node, dict):
            name = ".".join(path[:depth])
            raise FormatError(file, "was not changed", f"`{name}` is not an object")
    if config_format == "json":
        return _merge_json(text, path, entry, file)
    if config_format == "jsonc":
        return _ensure_final_newline(text, _merge_jsonc(text, path, entry, file))
    if config_format == "yaml":
        return _merge_yaml(text, path, entry, file)
    raise ValueError(f"{config_format} has no generic writer")


def remove(config_format: str, text: str, path: tuple[str, ...], file: Path) -> str:
    """`text` without `path`, everything else preserved."""
    if config_format == "json":
        return _remove_json(text, path, file)
    if config_format == "jsonc":
        return _remove_jsonc(text, path, file)
    if config_format == "yaml":
        return _remove_yaml(text, path, file)
    raise ValueError(f"{config_format} has no generic writer")


def fresh(config_format: str, path: tuple[str, ...], entry: dict) -> str:
    """A brand-new config file holding only our entry.

    Every format is produced by the same writer the next run will use, so the
    second install is a byte-for-byte no-op even for its first upgrade.
    """
    if config_format in ("json", "jsonc"):
        document: dict[str, Any] = {}
        _set_in(document, path, entry)
        if config_format == "json":
            return _dump_json(document)
        return _ensure_final_newline("", _merge_jsonc("", path, entry, Path("-")))
    if config_format == "yaml":
        return _merge_yaml("", path, entry, Path("-"))
    raise ValueError(f"{config_format} has no generic writer")


__all__ = [
    "SUPPORTED",
    "FormatError",
    "entry_of",
    "fresh",
    "merge",
    "read",
    "remove",
]
