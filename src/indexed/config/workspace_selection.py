"""``indexed.toml`` — the committed workspace definition (#344).

A workspace definition *selects* collections that already live in the global
store. It is never a store: it carries no collection data, no absolute paths and
no credentials, so it can be committed and two clones of the same repository
resolve the same selection. ``version = 2`` may also declare, in ``[sources]``,
how the repository's own collections are built.

Discovery walks up from the workspace to the nearest ``indexed.toml``, stopping
before ``$HOME`` — a definition belongs to a repository, not to the user's home
directory. No file found means *no selection*, which is the pre-#344 behaviour:
every collection in the resolved store is in scope.

This is the ``config`` layer: it may import the registry but never ``core`` or
``cli``.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Collection, Literal, Optional, Sequence

from indexed.utils.publish_lock import reading

from .collection_names import (
    STABLE_ID,
    is_valid_collection_name,
    may_hold_password,
    stored_names,
    trash_directories,
)
from .collections_registry import CollectionRegistry
from .errors import WorkspaceSelectionError
from .source_declarations import SourceDeclaration, parse_sources

#: The committed definition's file name, at the Git worktree root.
SELECTION_FILENAME = "indexed.toml"

#: The first format version. The key is required rather than defaulted, so a file
#: in a later format is never read as this one.
SELECTION_VERSION = 1

#: Adds ``[sources.<name>]`` declarations (#476).
SOURCES_VERSION = 2

_MANIFEST = "manifest.json"

# Only tomllib's position is repeated; its reason text can quote the file.
_TOML_POSITION = re.compile(r"\((at (?:line [0-9]+, column [0-9]+|end of document))\)$")


@dataclass(frozen=True)
class WorkspaceDefinition:
    """A parsed ``indexed.toml``, before it is resolved against a store."""

    path: Path
    version: int
    sources: tuple[SourceDeclaration, ...]
    use: tuple[str, ...]

    @property
    def entries(self) -> tuple[str, ...]:
        """Declared names, then ``use``."""
        return (*(source.name for source in self.sources), *self.use)


@dataclass(frozen=True)
class SelectedCollection:
    """One collection the workspace selects, resolved against the store."""

    name: str
    id: Optional[str] = None
    #: Position in ``[collections].use`` — kept so a resolved entry and an
    #: unresolved one can be put back into the order the user wrote (#340).
    position: int = 0


@dataclass(frozen=True)
class UnresolvedEntry:
    """A definition entry the store cannot serve yet.

    Data, not an exception. Two consumers read it, and neither may swallow it:
    a *search* degrades per source — it reports this entry as a `missing` source
    and answers from the rest (#340 R4). A *store command* (`index create`,
    `update`, `remove`, `watch`, `inspect`) keeps running and
    reports the entry so a user can resolve it (#344 follow-up).
    """

    entry: str
    name: str
    reason: str
    position: int = 0
    #: An ID unknown to this store must be replaced with a name in the definition.
    unknown_id: bool = False


@dataclass(frozen=True)
class WorkspaceSelection:
    """A resolved ``indexed.toml``: where it is and what it selects."""

    path: Path
    root: Path
    collections: tuple[SelectedCollection, ...]
    #: Entries that no longer resolve (strict resolution raises instead).
    unresolved: tuple[UnresolvedEntry, ...] = ()
    #: ``(name, refresh)`` of each declared source that sets one.
    refresh: tuple[tuple[str, int | Literal["off"]], ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        """The selected collection names that resolved, in definition order."""
        return tuple(collection.name for collection in self.collections)

    @property
    def scope(self) -> tuple[str, ...]:
        """Every intended name, resolved or not, in definition order."""
        ordered = [(entry.position, entry.name) for entry in self.collections]
        ordered += [(entry.position, entry.name) for entry in self.unresolved]
        return tuple(name for _position, name in sorted(ordered))

    def __contains__(self, name: object) -> bool:
        return name in self.names


# --- discovery ---------------------------------------------------------------


def find_definition(
    workspace: Path, *, home: Optional[Path] = None, any_entry: bool = False
) -> Optional[Path]:
    """The nearest ``indexed.toml`` at or above ``workspace``, or ``None``.

    The walk stops before ``home`` so a definition dropped in the user's home
    directory cannot silently scope every project beneath it. ``any_entry``
    also stops at a directory or broken link of that name.
    """
    current = Path(workspace).expanduser()
    if current.is_file():
        current = current.parent
    current = current.resolve()
    boundary = (Path.home() if home is None else Path(home)).expanduser().resolve()
    while True:
        if current == boundary:
            return None
        candidate = current / SELECTION_FILENAME
        if candidate.is_file() or (any_entry and os.path.lexists(candidate)):
            return candidate
        parent = current.parent
        if parent == current:
            return None
        current = parent


def find_git_root(workspace: Path) -> Optional[Path]:
    """The enclosing Git worktree root, or ``None``.

    A normal checkout has a ``.git/HEAD`` file. A linked worktree has a
    ``.git`` file pointing at its metadata.
    """
    current = Path(workspace).expanduser()
    if current.is_file():
        current = current.parent
    current = current.resolve()
    while True:
        marker = current / ".git"
        if marker.is_file() or (marker / "HEAD").is_file():
            return current
        parent = current.parent
        if parent == current:
            return None
        current = parent


# --- parsing -----------------------------------------------------------------


def load_definition(path: Path) -> WorkspaceDefinition:
    """Parse and validate the definition at ``path``.

    Raises :class:`WorkspaceSelectionError` naming the file and, where it
    applies, the offending key — a definition that cannot be read must never
    degrade into a wider or narrower scope.
    """
    path = Path(path)
    return _definition(_read_toml(path), path=path)


def parse_definition(text: str, path: Path) -> WorkspaceDefinition:
    """Validate ``text`` as the definition about to be created at ``path``."""
    return _definition(_parse_toml(text, path=path), path=path)


def _definition(raw: dict[str, object], *, path: Path) -> WorkspaceDefinition:
    understood = f"versions {SELECTION_VERSION} and {SOURCES_VERSION}"
    version = raw.get("version")
    if version is None:
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' is missing the required 'version' key "
            f"(this indexed understands {understood})."
        )
    if version not in (SELECTION_VERSION, SOURCES_VERSION):
        # Anything but a TOML-sized integer may be a value not worth repeating.
        if type(version) is int and version.bit_length() <= 64:
            problem = f"declares unsupported version {version}"
        else:
            problem = "needs 'version' to be a whole number"
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' {problem} "
            f"(this indexed understands {understood})."
        )

    if version == SELECTION_VERSION:
        collections = raw.get("collections")
        use = collections.get("use") if isinstance(collections, dict) else None
        if not isinstance(use, list) or not use:
            raise WorkspaceSelectionError(
                f"Workspace definition '{path}' needs a non-empty "
                "'[collections].use' array of collection names or ids."
            )
        return WorkspaceDefinition(
            path, SELECTION_VERSION, (), _use_entries(use, path=path)
        )

    return _load_sources_version(raw, version, path=path)


def _read_toml(path: Path) -> dict[str, object]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise WorkspaceSelectionError(
            f"Cannot read workspace definition '{path}': {exc}"
        ) from exc
    except UnicodeDecodeError:
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' is not valid UTF-8."
        ) from None
    return _parse_toml(text, path=path)


def _parse_toml(text: str, *, path: Path) -> dict[str, object]:
    try:
        return tomllib.loads(text)
    # ValueError covers TOMLDecodeError and oversized integers.
    except (ValueError, RecursionError) as exc:
        found = _TOML_POSITION.search(str(exc))
        position = f" {found[1]}" if found else ""
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' is not valid TOML{position}."
        ) from None


def _load_sources_version(
    raw: dict[str, object], version: object, *, path: Path
) -> WorkspaceDefinition:
    if type(version) is not int:
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' needs 'version' to be a whole number."
        )
    _refuse_unknown_keys(raw, {"version", "sources", "collections"}, "", path)
    sources = parse_sources(
        raw.get("sources", {}),
        path=path,
        root=find_git_root(path.parent) or path.parent,
    )
    collections = raw.get("collections", {})
    if not isinstance(collections, dict):
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' needs 'collections' to be a table."
        )
    _refuse_unknown_keys(collections, {"use"}, " in [collections]", path)
    use = collections.get("use", [])
    if not isinstance(use, list):
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' needs '[collections].use' to be an "
            "array of collection names or ids."
        )
    entries = _use_entries(use, path=path, v2=True)
    declared = {source.name for source in sources}
    for entry in entries:
        if entry in declared:
            raise WorkspaceSelectionError(
                f"Workspace definition '{path}' declares {entry!r} in [sources] and "
                "lists it in '[collections].use'; declaring is selecting, so remove "
                "it from 'use'."
            )
    if not sources and not entries:
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' selects nothing: add a [sources.<name>] "
            "table or a '[collections].use' entry."
        )
    return WorkspaceDefinition(path, SOURCES_VERSION, sources, entries)


def _use_entries(use: list[object], *, path: Path, v2: bool = False) -> tuple[str, ...]:
    entries: list[str] = []
    for entry in use:
        # Version 2 entries are printed in later messages: no controls, paths,
        # urls or `user:password@host`.
        if (
            not isinstance(entry, str)
            or not entry.strip()
            or (
                v2
                and not (
                    entry.isprintable()
                    and is_valid_collection_name(entry.strip())
                    and not may_hold_password(entry)
                )
            )
        ):
            # A version 2 message never prints a value from the file.
            try:
                shown = "" if v2 else f" {entry!r}"
            except ValueError:  # an integer above Python's digit limit
                shown = ""
            raise WorkspaceSelectionError(
                f"Workspace definition '{path}' has an invalid '[collections].use' "
                f"entry{shown}: expected a collection name or a stable id."
            )
        entries.append(entry.strip())
    return tuple(entries)


def _refuse_unknown_keys(
    table: dict[str, object], known: set[str], where: str, path: Path
) -> None:
    for key in table:
        if key not in known:
            raise WorkspaceSelectionError(
                f"Workspace definition '{path}' has unknown key {key!r}{where}; "
                "fix the spelling, or it may need a newer indexed."
            )


def read_definition(path: Path) -> tuple[str, ...]:
    """The definition's entries: declared names, then ``[collections].use``."""
    return load_definition(path).entries


# --- resolution --------------------------------------------------------------


def _has_manifest(directory: Path) -> bool:
    manifest = directory / _MANIFEST
    return (
        not directory.is_symlink() and not manifest.is_symlink() and manifest.is_file()
    )


def _is_served(collections_path: Path, name: str) -> bool:
    """Whether the store can serve ``name``: a directory with a manifest.

    A writer killed during its swap leaves only the ``.trash-`` directory. That counts:
    the search restores it, or names the real problem.
    """
    with reading(collections_path / name):
        return _has_manifest(collections_path / name) or any(
            map(_has_manifest, trash_directories(collections_path, name))
        )


def resolve_entries(
    entries: Sequence[str],
    *,
    path: Path,
    registry: CollectionRegistry,
    collections_path: Path,
    strict: bool = True,
    declared: Collection[str] = (),
) -> tuple[tuple[SelectedCollection, ...], tuple[UnresolvedEntry, ...]]:
    """Turn raw entries into collections, or raise naming the offending entry.

    The *file* is always strict: an unknown id form or a duplicate entry raises
    on every path, and so does an unreadable or unversioned file. The *store's
    contents* are the caller's decision: with ``strict=True`` an entry no
    collection serves is the historical fatal error; with ``strict=False`` it is
    returned as an :class:`UnresolvedEntry`, which a search names per source
    while the others answer (#340 R4) and a store command prints as one notice
    line while it runs the command that can create the collection.
    ``declared`` holds the ``[sources]`` names, whose remedy is ``indexed init``.
    """
    collections_path = Path(collections_path)
    stored = set(stored_names(collections_path))
    resolved: list[SelectedCollection] = []
    unresolved: list[UnresolvedEntry] = []
    seen: set[str] = set()
    for position, entry in enumerate(entries):
        collection_id: Optional[str] = None
        if STABLE_ID.match(entry):
            record = registry.by_id(entry)
            if record is None:
                reason = (
                    f"Workspace definition '{path}' selects collection id '{entry}', "
                    "which the shared registry does not know. An id binds one store's "
                    "record, so no command can create it: list the collection by name "
                    "instead (create it with `indexed index create <source> "
                    "--collection <name>`). `indexed index inspect` shows what this "
                    "store serves."
                )
                if strict:
                    raise WorkspaceSelectionError(reason)
                unresolved.append(
                    UnresolvedEntry(
                        entry=entry,
                        name=entry,
                        reason=reason,
                        position=position,
                        unknown_id=True,
                    )
                )
                continue
            name = record.name
            collection_id = record.id
        else:
            name = entry
            record = registry.find(name)
            collection_id = record.id if record is not None else None

        if name in seen:
            raise WorkspaceSelectionError(
                f"Workspace definition '{path}' selects collection '{name}' twice; a "
                "selection is a set, so remove the repeated entry."
            )
        seen.add(name)

        if name not in stored or not _is_served(collections_path, name):
            verb, remedy = (
                "selects",
                f"`indexed index create <source> --collection {name}`",
            )
            if name in declared:
                verb = "declares"
                remedy = f"`indexed init`, which builds what [sources.{name}] declares"
            reason = (
                f"Workspace definition '{path}' {verb} collection '{name}', which is "
                f"not in the store at '{collections_path}' yet. Create it with "
                f"{remedy}, then re-run; `indexed index inspect` lists what this "
                "store already holds."
            )
            if strict:
                raise WorkspaceSelectionError(reason)
            unresolved.append(
                UnresolvedEntry(
                    entry=entry, name=name, reason=reason, position=position
                )
            )
            continue

        resolved.append(
            SelectedCollection(name=name, id=collection_id, position=position)
        )
    return tuple(resolved), tuple(unresolved)


def load_selection(
    workspace: Path,
    *,
    registry: CollectionRegistry,
    collections_path: Path,
    home: Optional[Path] = None,
    strict: bool = True,
) -> Optional[WorkspaceSelection]:
    """Resolve the workspace's definition, or ``None`` when it has none."""
    path = find_definition(workspace, home=home)
    if path is None:
        return None
    definition = load_definition(path)
    collections, unresolved = resolve_entries(
        definition.entries,
        path=path,
        registry=registry,
        collections_path=collections_path,
        strict=strict,
        declared={source.name for source in definition.sources},
    )
    return WorkspaceSelection(
        path=path,
        root=path.parent,
        collections=collections,
        unresolved=unresolved,
        refresh=tuple(
            (source.name, source.refresh)
            for source in definition.sources
            if source.refresh is not None
        ),
    )
