"""``index search -i`` (R2); urls and paths come from indexed content: hostile."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import webbrowser
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import unquote, urlsplit

import typer

from indexed.core.result_identity import strip_control
from indexed.utils.provenance import chunk_parts

from .knowledge.commands.search_view import expand_command, hit_reference
from .utils import prompts
from .utils.components import print_error
from .utils.console import console, render_user_text
from . import output
from .utils.simple_output import is_simple_output

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .knowledge.commands.search_render import ChunkInfo

_NEW, _BACK, _QUIT = "new", "back", "quit"
# Where a "New search" run hands its results back to the loop.
_COLLECT = "indexed.search_browser.collect"
# Bidi and line-break characters that strip_control leaves in.
_REORDERING = re.compile(r"[\u061c\u2028\u2029\u2066-\u2069]")
_PLUS_LINE = {"vi", "vim", "nvim", "gvim", "nano", "emacs", "emacsclient", "micro"}
_GOTO = {"code", "code-insiders", "codium", "cursor", "windsurf"}
_PATH_LINE = {"subl", "zed", "hx", "helix"}
# cmd.exe reads these even without shell=True when the editor is a batch file.
_BATCH_UNSAFE = set('&|<>^%!"')


class _Refused(Exception):
    """Why a hit cannot be opened."""


def require_browser(ctx: typer.Context, json_output: bool) -> None:
    """Exit 2 before searching when nobody can browse."""
    if output.active():
        ctx.fail("--interactive cannot be used with --output json.")
    if json_output or is_simple_output():
        ctx.fail("--interactive cannot be used with --json or --simple-output.")
    if not prompts.can_prompt():
        ctx.fail(
            "--interactive needs a terminal on stdin and stdout, "
            "with CI and INDEXED_NO_INPUT unset."
        )


def browse(
    ctx: typer.Context,
    hits: list["ChunkInfo"],
    *,
    local_store: bool,
    root_of: Callable[[str], str | None],
) -> None:
    """Pick a hit, then act on it, until the person quits."""
    rerun = ctx.meta.get(_COLLECT)
    if rerun is not None:
        rerun.append((hits, local_store, root_of))
        return
    while (query := _pick(ctx, hits, local_store, root_of)) is not None:
        found: list[Any] = []
        _search(ctx, query, found)
        # A run that never got as far as results has already said why.
        if not found:
            return
        hits, local_store, root_of = found[0]


def _pick(
    ctx: typer.Context,
    hits: list["ChunkInfo"],
    local_store: bool,
    root_of: Callable[[str], str | None],
) -> str | None:
    """Act on picks; a new query to search for, or ``None`` to quit."""
    choices = [(str(index), _label(index, hit)) for index, hit in enumerate(hits)]
    choices += [(_NEW, "New search"), (_QUIT, "Quit")]
    while True:
        console.print()
        picked = prompts.select("Pick a hit:", choices)
        if picked == _QUIT:
            return None
        if picked == _NEW:
            return prompts.text("Search for:", required=True)
        hit = hits[int(picked)]
        token = hit_reference(hit)
        actions = [("expand", "Expand")] if token else []
        actions.append(("open", "Open"))
        if token:
            actions.append(("reference", "Show reference"))
        actions += [(_NEW, "New search"), (_BACK, "Back"), (_QUIT, "Quit")]
        while True:
            action = prompts.select(_label(int(picked), hit), actions)
            if action == _BACK:
                break
            if action == _QUIT:
                return None
            if action == _NEW:
                return prompts.text("Search for:", required=True)
            if action == "expand" and token:
                _expand(ctx, token)
            elif action == "reference" and token:
                _show_reference(token, local_store)
            elif action == "open":
                _open(hit, root_of)


def _search(ctx: typer.Context, query: str, found: list[Any]) -> None:
    """Run the search command again with the same options."""
    command: Any = ctx.command
    ctx.meta[_COLLECT] = found
    try:
        ctx.invoke(command.callback, **{**ctx.params, "query": query})
    finally:
        del ctx.meta[_COLLECT]


def _label(index: int, hit: "ChunkInfo") -> str:
    _, meta = chunk_parts(hit["chunk"])
    headings = [h for h in meta.get("headings") or [] if isinstance(h, str) and h]
    title = " > ".join(headings) or hit.get("heading") or ""
    name = meta.get("file_path") or hit.get("path") or hit["doc_id"]
    parts = [title, str(name).replace("\\", "/").rsplit("/", 1)[-1], hit["collection"]]
    cleaned = (_clean(part) for part in parts)
    return f"{index + 1}. " + " · ".join(part for part in cleaned if part)


def _expand(ctx: typer.Context, token: str) -> None:
    from .knowledge.commands import expand

    console.print()
    try:
        expand.expand(
            ctx,
            token,
            before=1,
            after=1,
            max_chunks=None,
            max_chars=None,
            json_output=False,
            verbose=False,
        )
    except typer.Exit:
        # The command already said why; the browser stays open.
        pass


def _show_reference(token: str, local_store: bool) -> None:
    command = expand_command(token, local_store=local_store)
    console.print(render_user_text(command, target=console), soft_wrap=True)


def _say(message: str) -> None:
    console.print(render_user_text(_clean(message), target=console), soft_wrap=True)


def _clean(text: str) -> str:
    return _REORDERING.sub("", strip_control(text))


def _open(hit: "ChunkInfo", root_of: Callable[[str], str | None]) -> None:
    """Open a web url in the browser, or a file of a files source in the editor."""
    _, meta = chunk_parts(hit["chunk"])
    comment = meta.get("commentUrl")
    target = comment if isinstance(comment, str) and comment else hit.get("url")
    target = target or hit.get("path") or ""
    try:
        if _clean(target) != target:
            raise _Refused("the address holds control characters")
        if target.lower().startswith(("http://", "https://")):
            _open_web(target)
        else:
            line = meta.get("start_line")
            _open_file(
                _local_file(target, root_of(hit["collection"])),
                line + 1 if isinstance(line, int) and line >= 0 else None,
            )
    except _Refused as exc:
        print_error(f"Cannot open: {exc}")
        if target:
            _say(target)


def _open_web(url: str) -> None:
    try:
        usable = bool(urlsplit(url).hostname) and not any(c.isspace() for c in url)
    except ValueError:
        usable = False
    if not usable:
        raise _Refused("not a usable web address")
    _say(f"Opening {url}")
    if not webbrowser.open(url):
        raise _Refused("no web browser is available")


def _local_file(target: str, root: str | None) -> str:
    """The existing file ``target`` names, inside the collection's files source."""
    path = target
    if target.startswith("file://"):
        path = target[len("file://") :]
        # Connectors write the path verbatim; other sources percent-encode it.
        if not os.path.exists(path):
            path = unquote(path)
    if "\x00" in path or not os.path.isabs(path) or path.startswith(("//", "\\\\")):
        raise _Refused("only http, https and local files can be opened")
    if root is None:
        raise _Refused("this collection does not read local files")
    # Real paths on both sides: a link inside the source must not lead out of it.
    try:
        base = os.path.realpath(os.path.expanduser(root), strict=True)
    except OSError, ValueError:
        raise _Refused("the collection's source cannot be resolved") from None
    path = os.path.realpath(path)
    if not Path(path).is_relative_to(base):
        raise _Refused("the file is outside the collection's source")
    if not os.path.isfile(path):
        raise _Refused("the file does not exist")
    return path


def _open_file(path: str, line: int | None) -> None:
    setting = os.getenv("VISUAL") or os.getenv("EDITOR") or ""
    try:
        command = shlex.split(setting, posix=os.name != "nt")
    except ValueError:
        raise _Refused("$VISUAL or $EDITOR cannot be parsed") from None
    if not command:
        raise _Refused("set $VISUAL or $EDITOR")
    program = shutil.which(command[0].strip('"'))
    if program is None:
        raise _Refused(f"editor not found: {command[0]}")
    name = Path(program).name.lower()
    if name.endswith((".cmd", ".bat")) and _BATCH_UNSAFE & set(path):
        raise _Refused("the file name is unsafe for a batch-file editor")
    name = name.rsplit(".", 1)[0] if name.endswith((".exe", ".cmd", ".bat")) else name
    where = [path]
    if line and name in _PLUS_LINE:
        where = [f"+{line}", path]
    elif line and name in _GOTO:
        where = ["--goto", f"{path}:{line}"]
    elif line and name in _PATH_LINE:
        where = [f"{path}:{line}"]
    try:
        subprocess.run([program, *command[1:], *where], check=False)
    except KeyboardInterrupt:
        # Ctrl+C ends the wait, not the browser.
        console.print()
    except OSError as exc:
        raise _Refused(f"editor failed to start: {exc}") from None
