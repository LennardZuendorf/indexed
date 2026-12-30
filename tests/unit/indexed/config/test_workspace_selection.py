"""Unit tests for the committed workspace definition ``indexed.toml`` (#344).

No collections are indexed here: these pin the contract of the file — discovery
bounded by ``$HOME``, a versioned parse, resolution against the global store, and
the fail-closed rules that stop a typo from silently widening or emptying the
scope.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from indexed.config.collections_registry import CollectionRegistry
from indexed.config.workspace_selection import (
    SELECTION_FILENAME,
    SelectedCollection,
    WorkspaceSelection,
    WorkspaceSelectionError,
    find_definition,
    find_git_root,
    load_definition,
    load_selection,
    read_definition,
)
from tests.conftest import write_registry


@pytest.fixture
def global_root(tmp_path: Path) -> Path:
    return tmp_path / "global"


@pytest.fixture
def store(global_root: Path) -> Path:
    """The global collections root, with two readable collections in it."""
    root = global_root / "data" / "collections"
    for name in ("indexed-docs", "indexed-code"):
        (root / name).mkdir(parents=True)
        (root / name / "manifest.json").write_text(json.dumps({"name": name}))
    return root


@pytest.fixture
def registry(global_root: Path, store: Path) -> CollectionRegistry:
    write_registry(global_root, "indexed-docs", "indexed-code")
    return CollectionRegistry(global_root=global_root)


def write_definition(root: Path, body: str) -> Path:
    path = root / SELECTION_FILENAME
    path.write_text(body, encoding="utf-8")
    return path


def record_id(registry: CollectionRegistry, name: str) -> str:
    record = registry.find(name)
    assert record is not None, name
    return record.id


VALID = """\
version = 1

[collections]
use = ["indexed-docs"]
"""


# --- discovery ---------------------------------------------------------------


def test_find_definition_walks_up_from_a_subdirectory(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    write_definition(root, VALID)

    assert find_definition(root / "src" / "pkg") == root / SELECTION_FILENAME


def test_find_definition_stops_before_home(tmp_path: Path):
    home = tmp_path / "home"
    (home / "repo" / "src").mkdir(parents=True)
    write_definition(home, VALID)  # a definition in $HOME must not be picked up

    assert find_definition(home / "repo" / "src", home=home) is None


def test_find_definition_absent_is_none(tmp_path: Path):
    (tmp_path / "repo").mkdir()

    assert find_definition(tmp_path / "repo") is None


def test_find_git_root_ignores_an_empty_git_marker(tmp_path: Path):
    root = tmp_path / "repo"
    nested = root / "nested"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (nested / ".git").mkdir(parents=True)

    assert find_git_root(nested) == root


def test_find_git_root_accepts_a_worktree_git_file(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / ".git").write_text("gitdir: /elsewhere/.git/worktrees/repo\n")

    assert find_git_root(root / "src") == root


# --- parsing -----------------------------------------------------------------


def test_read_definition_returns_entries_in_order(tmp_path: Path):
    path = write_definition(
        tmp_path,
        'version = 1\n\n[collections]\nuse = ["indexed-code", "indexed-docs"]\n',
    )

    assert read_definition(path) == ("indexed-code", "indexed-docs")


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ('[collections]\nuse = ["indexed-docs"]\n', "version"),
        ('version = 3\n\n[collections]\nuse = ["indexed-docs"]\n', "version 3"),
        ("version = 1\n", "collections].use"),
        ("version = 1\n\n[collections]\nuse = []\n", "collections].use"),
        ('version = 1\n\n[collections]\nuse = "indexed-docs"\n', "collections].use"),
        ('version = 1\n\n[collections]\nuse = [""]\n', "collections].use"),
        ("version = = 1\n", "TOML"),
    ],
)
def test_read_definition_is_loud(tmp_path: Path, body: str, fragment: str):
    path = write_definition(tmp_path, body)

    with pytest.raises(WorkspaceSelectionError) as excinfo:
        read_definition(path)

    message = str(excinfo.value)
    assert str(path) in message
    assert fragment in message


# --- resolution --------------------------------------------------------------


def test_load_selection_resolves_names_against_the_store(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    write_definition(tmp_path, VALID)

    selection = load_selection(
        tmp_path, registry=registry, collections_path=store, home=tmp_path.parent
    )

    assert isinstance(selection, WorkspaceSelection)
    assert selection.path == tmp_path / SELECTION_FILENAME
    assert selection.names == ("indexed-docs",)
    assert selection.collections == (
        SelectedCollection(name="indexed-docs", id=record_id(registry, "indexed-docs")),
    )


def test_load_selection_resolves_stable_ids(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    collection_id = record_id(registry, "indexed-code")
    write_definition(
        tmp_path, f'version = 1\n\n[collections]\nuse = ["{collection_id}"]\n'
    )

    selection = load_selection(
        tmp_path, registry=registry, collections_path=store, home=tmp_path.parent
    )

    assert selection is not None
    assert selection.names == ("indexed-code",)


def test_two_clones_resolve_the_same_selection(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    """R1: the definition is portable — a second clone resolves identically."""
    collection_id = record_id(registry, "indexed-docs")
    original = tmp_path / "clone-a"
    (original / ".git").mkdir(parents=True)
    (original / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    write_definition(
        original, f'version = 1\n\n[collections]\nuse = ["{collection_id}"]\n'
    )

    clone = tmp_path / "clone-b"
    (clone / ".git").mkdir(parents=True)
    (clone / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    shutil.copy(original / SELECTION_FILENAME, clone / SELECTION_FILENAME)

    first = load_selection(
        original, registry=registry, collections_path=store, home=tmp_path.parent
    )
    second = load_selection(
        clone, registry=registry, collections_path=store, home=tmp_path.parent
    )

    assert first is not None and second is not None
    assert first.names == second.names == ("indexed-docs",)
    assert first.collections == second.collections
    # Nothing machine-specific travels with the committed file.
    assert str(tmp_path) not in (clone / SELECTION_FILENAME).read_text(encoding="utf-8")


def test_unknown_name_names_the_file_and_entry(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    write_definition(tmp_path, 'version = 1\n\n[collections]\nuse = ["nope"]\n')

    with pytest.raises(WorkspaceSelectionError) as excinfo:
        load_selection(
            tmp_path, registry=registry, collections_path=store, home=tmp_path.parent
        )

    message = str(excinfo.value)
    assert "nope" in message
    assert str(tmp_path / SELECTION_FILENAME) in message
    # The remedy is the command that actually exists and actually fixes it.
    assert "indexed index create" in message
    assert "indexed index inspect" in message


def test_unknown_stable_id_is_loud(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    unknown = "0" * 32
    write_definition(tmp_path, f'version = 1\n\n[collections]\nuse = ["{unknown}"]\n')

    with pytest.raises(WorkspaceSelectionError) as excinfo:
        load_selection(
            tmp_path, registry=registry, collections_path=store, home=tmp_path.parent
        )

    assert "0" * 32 in str(excinfo.value)
    # An id binds one store's record, so the remedy is a name entry — and the
    # message must not point at a command that cannot fix it.
    assert "indexed index create" in str(excinfo.value)
    assert "by name" in str(excinfo.value)


def test_registered_but_missing_data_is_loud(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    write_definition(tmp_path, 'version = 1\n\n[collections]\nuse = ["indexed-docs"]\n')
    (store / "indexed-docs" / "manifest.json").unlink()
    (store / "indexed-docs").rmdir()

    with pytest.raises(WorkspaceSelectionError) as excinfo:
        load_selection(
            tmp_path, registry=registry, collections_path=store, home=tmp_path.parent
        )

    assert "indexed-docs" in str(excinfo.value)


def test_duplicate_entry_is_loud(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    collection_id = registry.find("indexed-docs").id
    write_definition(
        tmp_path,
        f'version = 1\n\n[collections]\nuse = ["indexed-docs", "{collection_id}"]\n',
    )

    with pytest.raises(WorkspaceSelectionError) as excinfo:
        load_selection(
            tmp_path, registry=registry, collections_path=store, home=tmp_path.parent
        )

    assert "indexed-docs" in str(excinfo.value)


DECLARED = """\
version = 2

[sources.indexed-docs]
type = "files"
path = "."
"""


def test_declared_names_come_before_use(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    write_definition(tmp_path, DECLARED + '[collections]\nuse = ["indexed-code"]\n')

    selection = load_selection(
        tmp_path, registry=registry, collections_path=store, home=tmp_path.parent
    )

    assert selection is not None
    assert selection.scope == ("indexed-docs", "indexed-code")
    assert selection.unresolved == ()


def test_an_unbuilt_declared_source_names_the_command_that_builds_it(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    write_definition(
        tmp_path,
        'version = 2\n\n[sources.ghost]\ntype = "files"\npath = "."\n\n'
        '[collections]\nuse = ["other"]\n',
    )

    selection = load_selection(
        tmp_path,
        registry=registry,
        collections_path=store,
        home=tmp_path.parent,
        strict=False,
    )

    assert selection is not None
    declared, used = selection.unresolved
    assert "`indexed init`, which builds what [sources.ghost]" in declared.reason
    # A `use` entry has no declared type to name.
    assert "`indexed index create <source> --collection other`" in used.reason


def test_a_declared_name_also_used_by_id_is_a_duplicate(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    collection_id = record_id(registry, "indexed-docs")
    write_definition(tmp_path, DECLARED + f'[collections]\nuse = ["{collection_id}"]\n')

    with pytest.raises(WorkspaceSelectionError, match="'indexed-docs' twice"):
        load_selection(
            tmp_path, registry=registry, collections_path=store, home=tmp_path.parent
        )


@pytest.mark.parametrize("entry", [r"bad\u001b[2J", r"indexed-code\n"])
def test_a_control_character_in_a_v2_use_entry_is_refused_unprinted(
    tmp_path: Path, entry: str
):
    path = write_definition(
        tmp_path, f'version = 2\n[collections]\nuse = ["{entry}"]\n'
    )

    with pytest.raises(WorkspaceSelectionError) as excinfo:
        read_definition(path)

    message = str(excinfo.value)
    assert "collections].use" in message
    assert "bad" not in message and "indexed-code" not in message
    assert message.isprintable()


@pytest.mark.parametrize("entry", ["/home/me/x", "https://u:pw@h", "../x"])
def test_a_path_or_url_in_a_v2_use_entry_is_refused_unprinted(
    tmp_path: Path, entry: str
):
    path = write_definition(
        tmp_path, f'version = 2\n[collections]\nuse = ["{entry}"]\n'
    )
    with pytest.raises(WorkspaceSelectionError) as excinfo:
        load_definition(path)
    message = str(excinfo.value)
    assert str(path) in message and "[collections].use" in message
    assert entry not in message.replace(str(path), "")
    assert "pw" not in message.replace(str(path), "")


def test_a_v2_use_entry_with_credentials_is_refused_unprinted(tmp_path: Path):
    path = write_definition(
        tmp_path, 'version = 2\n[collections]\nuse = ["user:hunter2@host"]\n'
    )
    with pytest.raises(WorkspaceSelectionError) as excinfo:
        load_definition(path)
    message = str(excinfo.value)
    assert "invalid '[collections].use' entry:" in message
    assert "hunter2" not in message


@pytest.mark.parametrize("entry", ["docs@v2", "team:docs", "docs@v2:latest"])
def test_a_v2_use_entry_may_hold_a_colon_or_an_at_sign(tmp_path: Path, entry: str):
    path = write_definition(
        tmp_path, f'version = 2\n[collections]\nuse = ["{entry}"]\n'
    )
    assert load_definition(path).use == (entry,)


def test_a_v2_use_entry_may_be_a_stable_id_or_a_name(tmp_path: Path):
    path = write_definition(
        tmp_path, f'version = 2\n[collections]\nuse = ["{"a" * 32}", " docs "]\n'
    )
    assert load_definition(path).use == ("a" * 32, "docs")


def test_version_1_use_entries_are_not_checked_as_names(tmp_path: Path):
    entries = ("/home/me/x", "https://u:pw@h", "../x", "u:pw@h")
    body = ", ".join(f'"{entry}"' for entry in entries)
    path = write_definition(tmp_path, f"version = 1\n[collections]\nuse = [{body}]\n")
    assert load_definition(path).use == entries


def test_no_definition_returns_none(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    (tmp_path / "repo").mkdir()

    assert (
        load_selection(
            tmp_path / "repo", registry=registry, collections_path=store, home=tmp_path
        )
        is None
    )


def test_definition_writes_nothing_into_the_workspace(
    tmp_path: Path, registry: CollectionRegistry, store: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    write_definition(repo, VALID)

    load_selection(repo, registry=registry, collections_path=store, home=tmp_path)

    assert sorted(p.name for p in repo.iterdir()) == [SELECTION_FILENAME]


@pytest.mark.parametrize("version", [1, 2])
def test_any_line_ending_reads_the_same(tmp_path: Path, version: int):
    body = VALID.replace("version = 1", f"version = {version}")
    path = tmp_path / SELECTION_FILENAME
    for newline in ("\n", "\r\n", "\r"):
        path.write_bytes(body.replace("\n", newline).encode())
        assert read_definition(path) == ("indexed-docs",)
