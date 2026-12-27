"""``indexed init`` writes a repository's first ``indexed.toml`` (#476 slice 4).

The file is only ever created, never edited, and only after a confirmation or
``--write-definition``.

Heavy imports stay inside functions, so ``indexed init --help`` stays fast.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import typer

from indexed.cli import init_sources, output
from indexed.cli.utils import prompts
from indexed.cli.utils.components import print_error
from indexed.cli.utils.console import console, render_user_text


def offer_definition(workspace: Path, *, write: bool) -> bool:
    """Create the file if asked for or confirmed; True if one may now apply.

    ``write`` is ``--write-definition``: no question, and a place that cannot
    hold the file is an error.
    """
    from indexed.config.workspace_selection import find_definition

    existing = find_definition(workspace)
    if existing is not None:
        if write:
            _line(f"'{existing}' already exists; --write-definition left it alone.")
        return False
    root, problem = _target(workspace)
    if root is None:
        if write:
            raise typer.BadParameter(problem, param_hint="'--write-definition'")
        return False
    path = root / "indexed.toml"
    if not write and not (
        init_sources._interactive()
        and prompts.confirm(
            f"No indexed.toml here. Create '{path}' to index this repository's files?",
            default=False,
        )
    ):
        return False
    try:
        write_definition(root)
    except FileExistsError:
        _line(f"'{path}' appeared meanwhile; left it alone.")
    except OSError as exc:
        message = f"Cannot create '{path}': {exc.strerror}"
        output.error("storage_error", message)
        print_error(message)
        raise typer.Exit(1) from None
    else:
        _line(f"Created '{path}'. Commit it to share it.")
    return True


def check_writable(workspace: Path) -> None:
    """Refuse ``--write-definition`` early, before any model download."""
    from indexed.config.workspace_selection import find_definition

    if find_definition(workspace) is None:
        root, problem = _target(workspace)
        if root is None:
            raise typer.BadParameter(problem, param_hint="'--write-definition'")


def _target(workspace: Path) -> tuple[Path | None, str]:
    """The Git root that may get the file, or why there is none."""
    from indexed.config.workspace_selection import find_git_root

    current = workspace.resolve()
    root = find_git_root(current)
    if root is None:
        return None, "indexed.toml is only created inside a Git repository"
    home = Path.home().resolve()
    # Discovery stops before the home directory, so a file there is never read.
    if current.is_relative_to(home) and home.is_relative_to(root):
        return None, "an indexed.toml in or above the home directory is ignored"
    path = root / "indexed.toml"
    # A directory or a symlink leading nowhere useful: not ours to replace.
    if os.path.lexists(path):
        return None, f"'{path}' exists but is not a file"
    return root, ""


def write_definition(root: Path) -> None:
    """Create ``root/indexed.toml``; raises ``FileExistsError`` rather than replace."""
    text = (
        f'version = 2\n\n[sources.{_source_name(root)}]\ntype = "files"\npath = "."\n'
    )
    # Exclusive creation also refuses a symlink, wherever it points.
    with open(root / "indexed.toml", "x", encoding="utf-8", newline="\n") as file:
        file.write(text)


def _source_name(root: Path) -> str:
    """The directory name as a collection name that is also a bare TOML key."""
    from indexed.config.collection_names import STABLE_ID

    name = re.sub(r"[^A-Za-z0-9_-]+", "-", root.name)[:64].strip("-_") or "repository"
    return f"repo-{name}" if STABLE_ID.match(name) else name


def _line(text: str) -> None:
    console.print(render_user_text(text, target=console), soft_wrap=True)
