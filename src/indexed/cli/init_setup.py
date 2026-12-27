"""Interactive setup of a new ``indexed.toml``, for ``init`` and after ``create``.

It only ever creates the file, and asks for no credential: building stays with
``build_sources``.

Heavy imports stay inside functions, so ``indexed init --help`` stays fast.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import typer

from indexed.cli import init_sources, output
from indexed.cli.init_definition import _source_name, _target, create_file
from indexed.cli.utils import masking, prompts
from indexed.cli.utils.components import print_error, print_warning
from indexed.cli.utils.console import console, render_user_text
from indexed.cli.utils.simple_output import is_simple_output

if TYPE_CHECKING:
    from indexed.cli.composition import CliContext


@dataclass(frozen=True)
class Field:
    """One ``indexed.toml`` key to ask for; ``{root}`` in a label is the file's folder."""

    key: str
    label: str
    kind: Literal["path", "text", "list", "bool", "int"] = "text"
    required: bool = False
    #: A ``bool`` key's default, which is left out of the file.
    default: bool = True


_ATLASSIAN_URL = Field("url", "Base URL", required=True)

#: Type -> the keys asked for. ``database_filters`` is a nested table: hand-written only.
FIELDS: dict[str, tuple[Field, ...]] = {
    "files": (
        Field("path", "Folder or file, relative to {root}", "path", required=True),
        Field("include", "Include patterns, comma-separated (empty: all)", "list"),
        Field("exclude", "Exclude patterns, comma-separated (empty: none)", "list"),
        Field("respect_gitignore", "Respect .gitignore?", "bool"),
    ),
    "github": (
        Field("repos", "Repositories (owner/name, comma-separated)", "list", True),
        Field("url", "GitHub URL (empty: github.com)"),
    ),
    "jira": (_ATLASSIAN_URL, Field("query", "JQL query", required=True)),
    "confluence": (_ATLASSIAN_URL, Field("query", "CQL query", required=True)),
    "outline": (Field("url", "Outline URL (empty: cloud)"),),
    "notion": (
        Field("pages", "Page IDs, comma-separated (empty: all shared)", "list"),
        Field("databases", "Database IDs, comma-separated (empty: all shared)", "list"),
        Field("exclude", "IDs to exclude, comma-separated (empty: none)", "list"),
    ),
    "slack": (
        Field("channels", "Channels (names or IDs, comma-separated)", "list", True),
        Field("max_age_days", "Maximum age in days (empty: default)", "int"),
        Field("max_threads", "Maximum threads (empty: default)", "int"),
        Field("include_files", "Include files?", "bool"),
    ),
}


def offer_setup(
    workspace: Path, context: CliContext, *, preselected: str | None = None
) -> bool:
    """Ask for and create ``indexed.toml``; True only if this run wrote it."""
    if not _can_offer():
        return False
    root = _location(workspace, context)
    if root is None:
        return False
    path = root / "indexed.toml"
    if not prompts.confirm(
        f"Set up a search config here? It writes '{path}'; searches in this folder "
        "will then cover only what the file lists.",
        default=False,
    ):
        return False
    collections_path = context.collections_path
    use = _ask_use(collections_path, preselected)
    sources = _ask_sources(root, collections_path, use)
    if not use and not sources:
        _line("Nothing chosen; no file written.")
        return False
    return _write(path, _render(use, sources))


def offer_after_create(collection: str, *, mode_override: Any) -> None:
    """The same offer after ``index create``; it never fails the create."""
    if mode_override == "local" or not _can_offer():
        return
    from indexed.cli.composition import resolve_collections_context
    from indexed.cli.utils.storage_info import report_selection_notices

    def resolve() -> CliContext:
        return resolve_collections_context(
            mode_override=mode_override, strict_selection=False
        )

    try:
        if not offer_setup(Path.cwd(), resolve(), preselected=collection):
            return
        context = resolve()
        report_selection_notices(context, include_unresolved=False)
        if init_sources.build_sources(context, rebuild_changed=False).failed:
            print_warning(
                "Not every declared source was built. Fix the causes above and run "
                "`indexed init`."
            )
    except KeyboardInterrupt:
        console.print("Cancelled")
    except typer.Exit:  # whatever stopped it has said why
        pass
    except Exception as exc:  # the collection is created; only the extra step failed
        print_warning(f"Search config setup failed: {masking.clean_external(str(exc))}")


def _can_offer() -> bool:
    return (
        init_sources._interactive() and not is_simple_output() and not output.active()
    )


def _location(workspace: Path, context: CliContext) -> Path | None:
    """The folder that may get a new file, or ``None`` when none should."""
    from indexed.config import has_local_config
    from indexed.config.storage import get_collections_path, get_global_root
    from indexed.config.collections_registry import WorkspacePointers
    from indexed.config.workspace_selection import find_definition, find_git_root

    current = workspace.resolve()
    if find_definition(current) is not None:
        return None
    # A file moves this folder to the global store, which would strand a local one.
    if context.collections_path != get_collections_path(get_global_root()):
        return None
    home = Path.home().resolve()
    git_root = find_git_root(current)
    root = git_root or current
    if home.is_relative_to(root):
        return None
    for folder in {current, root}:
        if has_local_config(folder) or WorkspacePointers(folder).shared_root():
            return None
    if git_root is not None:
        return _target(current)[0]
    return None if os.path.lexists(root / "indexed.toml") else root


# --- existing collections ----------------------------------------------------


def _usable(name: str) -> bool:
    """Whether the parser takes ``name``, as a table name and as a ``use`` entry."""
    from indexed.config.collection_names import (
        STABLE_ID,
        is_valid_collection_name,
        may_hold_password,
    )

    return (
        is_valid_collection_name(name)
        and name == name.strip()
        and name.isprintable()
        and len(name.encode()) <= 255
        and not STABLE_ID.match(name)
        and not may_hold_password(name)
    )


def _ask_use(collections_path: Path, preselected: str | None) -> list[str]:
    from indexed.config.collection_names import stored_names

    names = [
        name
        for name in stored_names(collections_path)
        if _usable(name) and (collections_path / name / "manifest.json").is_file()
    ]
    if not names:
        return []
    return prompts.checkbox(
        "Which existing collections should searches here include?",
        [(name, name) for name in names],
        required=False,
        checked=(preselected,) if preselected in names else (),
    )


# --- new sources -------------------------------------------------------------


def _ask_sources(
    root: Path, collections_path: Path, use: list[str]
) -> dict[str, dict[str, Any]]:
    from indexed.cli.knowledge.commands._create_schema import SOURCE_SPECS
    from indexed.config.source_declarations import SOURCE_KEYS

    sources: dict[str, dict[str, Any]] = {}
    while prompts.confirm("Add a new source?", default=not (use or sources)):
        kind = prompts.select(
            "Source type:",
            [(key, SOURCE_SPECS[key].display_name) for key in SOURCE_KEYS],
        )
        options: dict[str, Any] = {}
        for field in FIELDS[kind]:
            value = _ask_field(field, root)
            if value is not None:
                options[field.key] = value
        name = _ask_name(root, collections_path, kind, options, use, sources)
        sources[name] = {"type": kind, **options}
    return sources


def _ask_field(field: Field, root: Path) -> Any:
    """The value to write, or ``None`` to leave the key out."""
    from indexed.config.source_declarations import expected_value

    label = f"{field.label.format(root=root)}:"
    if field.kind == "bool":
        answer = prompts.confirm(label, default=field.default)
        return None if answer == field.default else answer
    while True:
        if field.kind == "path":
            raw = prompts.text(label, default=".") or "."
        else:
            raw = prompts.text(label, required=field.required)
        value: Any = raw
        if field.kind == "list":
            value = [item.strip() for item in raw.split(",") if item.strip()]
        if not value and not field.required:
            return None
        if field.kind == "int" and re.fullmatch(r"[0-9]{1,9}", raw):
            value = int(raw)
        # The parser's own rule; its message never repeats the value.
        problem = expected_value(
            field.key, value, path=root / "indexed.toml", root=root
        )
        if problem:
            print_error(f"'{field.key}' needs to be {problem}.")
        elif field.kind == "path" and not (root / raw).exists():
            print_error(f"Nothing exists there under {root}.")
        else:
            return value


def _ask_name(
    root: Path,
    collections_path: Path,
    kind: str,
    options: dict[str, Any],
    use: list[str],
    sources: dict[str, dict[str, Any]],
) -> str:
    from indexed.config.source_declarations import SourceDeclaration
    from indexed.core.engine import preflight_create

    default = _default_name(root, kind, options, {*use, *sources})
    while True:
        name = prompts.text("Collection name:", default=default, required=True)
        if not _usable(name):
            print_error(
                "Not a usable collection name: use a plain directory name, not a "
                "stable id."
            )
            continue
        if name in use:
            print_error(
                f"'{name}' is already picked from the existing collections; "
                "choose another name."
            )
            continue
        if name in sources:
            print_error(f"'{name}' is already declared; choose another name.")
            continue
        try:
            preflight_create(name, collections_path=str(collections_path))
        except Exception as exc:  # legacy or ambiguous owner, unusable path
            print_error(masking.clean_external(str(exc)))
            continue
        declared = SourceDeclaration(name, kind, options)
        report = init_sources._assess(declared, root, str(collections_path))
        if report.state in ("conflict", "unusable"):
            print_error(masking.clean_external(report.detail))
            continue
        if report.state == "changed":
            print_warning(f"'{name}' exists with other options ({report.detail}).")
        return name


def _default_name(root: Path, kind: str, options: dict[str, Any], taken: set) -> str:
    """Named after this folder, since every project shares the store."""
    base = _source_name(root)
    if kind != "files":
        base = f"{base}-{kind}"
    elif options["path"] != ".":
        base = f"{base}-{_source_name(root / options['path'])}"
    name, number = base, 1
    while name in taken:
        number += 1
        name = f"{base}-{number}"
    return name


# --- writing -----------------------------------------------------------------


def _render(use: list[str], sources: dict[str, dict[str, Any]]) -> str:
    import tomlkit

    document = tomlkit.document()
    document.add("version", 2)
    if sources:
        tables = tomlkit.table(is_super_table=True)
        for name, options in sources.items():
            table = tomlkit.table()
            table.update(options)
            tables.add(name, table)
        document.add(tomlkit.nl())
        document.add("sources", tables)
    if use:
        collections = tomlkit.table()
        collections.add("use", use)
        document.add(tomlkit.nl())
        document.add("collections", collections)
    return tomlkit.dumps(document)


def _write(path: Path, text: str) -> bool:
    from indexed.config.workspace_selection import parse_definition

    parse_definition(text, path)  # never leave a file no command can read
    console.print()
    for line in text.splitlines():
        _line(f"  {line}")
    if not prompts.confirm(f"Create '{path}'?", default=True):
        _line("No file written.")
        return False
    try:
        create_file(path, text)
    except FileExistsError:
        _line(f"'{path}' appeared meanwhile; left it alone.")
        return False
    except OSError as exc:
        message = f"Cannot create '{path}': {exc.strerror}"
        output.error("storage_error", message)
        print_error(message)
        raise typer.Exit(1) from None
    _line(f"Created '{path}'. Commit it to share it.")
    return True


def _line(text: str) -> None:
    console.print(render_user_text(text, target=console), soft_wrap=True)
