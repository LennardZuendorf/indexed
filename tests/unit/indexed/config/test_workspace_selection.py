"""Unit tests for the committed workspace definition ``indexed.toml`` (#344).

No collections are indexed here: these pin the contract of the file — discovery
bounded by ``$HOME``, a versioned parse, resolution against the global store, and
the fail-closed rules that stop a typo from silently widening or emptying the
scope.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import tomllib
from pathlib import Path

import pytest
import tomlkit

from indexed.config.collections_registry import CollectionRegistry
from indexed.config.workspace_selection import (
    SELECTION_FILENAME,
    SelectedCollection,
    WorkspaceSelection,
    WorkspaceSelectionError,
    add_collection,
    find_definition,
    find_git_root,
    load_definition,
    load_selection,
    read_definition,
    remove_collection,
    render_definition,
)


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
    reg = CollectionRegistry(global_root=global_root)
    for name in ("indexed-docs", "indexed-code"):
        reg.add(name=name, engine="v2", path=name, workspace=str(store))
    return reg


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
    write_definition(
        original, f'version = 1\n\n[collections]\nuse = ["{collection_id}"]\n'
    )

    clone = tmp_path / "clone-b"
    (clone / ".git").mkdir(parents=True)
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
    assert "`indexed index create files --collection ghost`" in declared.reason
    assert "[sources.ghost]" in declared.reason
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


# --- writing (migration + rollback) -----------------------------------------


def test_render_definition_round_trips(tmp_path: Path):
    body = render_definition(["abc"])

    path = write_definition(tmp_path, body)
    assert read_definition(path) == ("abc",)
    assert "indexed.toml" in body


def test_add_collection_creates_then_appends(tmp_path: Path):
    path = add_collection(tmp_path, "aaa")
    assert read_definition(path) == ("aaa",)

    add_collection(tmp_path, "bbb")
    assert read_definition(path) == ("aaa", "bbb")

    add_collection(tmp_path, "bbb")  # idempotent
    assert read_definition(path) == ("aaa", "bbb")


def test_add_collection_leaves_a_listed_name_alone_in_version_1(tmp_path: Path):
    body = '# ours\nversion = 1\n[collections]\nuse = ["docs"]\n'
    path = write_definition(tmp_path, body)

    add_collection(tmp_path, "aaa", name="docs")

    assert path.read_text() == body


def test_remove_collection_drops_the_entry_then_the_file(tmp_path: Path):
    add_collection(tmp_path, "aaa")
    add_collection(tmp_path, "bbb")

    assert remove_collection(tmp_path, "aaa") is True
    assert read_definition(tmp_path / SELECTION_FILENAME) == ("bbb",)

    assert remove_collection(tmp_path, "bbb") is True
    assert not (tmp_path / SELECTION_FILENAME).exists()
    assert remove_collection(tmp_path, "bbb") is False


# --- writing a version 2 file (#476) -----------------------------------------

ID = "a" * 32
OTHER = "b" * 32

SOURCES = """\
# keep me
version = 2

[sources.docs]
type = "files" # and me
path = "."
"""


def put(root: Path, body: str) -> Path:
    path = root / SELECTION_FILENAME
    path.write_bytes(body.encode("utf-8"))
    return path


def survives(path: Path, original: str) -> None:
    """Every line outside `use` and the line endings are still there."""
    edited = path.read_bytes().decode()
    head = original.split("[collections]")[0]
    assert edited.startswith(head)
    assert re.findall(r"#[^\r\n]*", edited) == re.findall(r"#[^\r\n]*", original)
    if "\r\n" in original:
        assert edited.count("\r\n") == edited.count("\n")
    else:
        assert "\r" not in edited


@pytest.mark.parametrize(
    "table",
    [
        '[collections]\nuse = ["other"]\n',
        '[collections]\nuse = ["other",]\n',
        '[collections]\nuse = [\n  "other",\n]\n',
        '[collections]\nuse = [\n  "other"\n]\n',
        '[collections]\nuse = [\n  "other" # why\n]\n',
        '[collections]\nuse = [\n  "other", # why\n  # and\n]\n',
        "[collections]\nuse = [\"other\", 'two'] # end\n",
        "[collections]\nuse = []\n",
        "[collections]\nuse = [ # why\n]\n",
        "[collections] # why\n",
        '[collections]\nuse = [\n  "other"\n  # why\n]\n',
        '[collections]\nuse = ["other", "two", # why\n]\n',
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_add_then_remove_keeps_the_rest_of_the_file(
    tmp_path: Path, table: str, newline: str
):
    body = f"{SOURCES}\n{table}".replace("\n", newline)
    path = put(tmp_path, body)
    before = load_definition(path)

    add_collection(tmp_path, ID, name="migrated")

    added = load_definition(path)
    assert added.use == (*before.use, ID)
    assert added.sources == before.sources
    survives(path, body)

    assert remove_collection(tmp_path, ID) is True
    assert load_definition(path) == before


@pytest.mark.parametrize(
    "body",
    [
        f"{SOURCES}\n[collections]\n",
        f"collections = {{}}\n{SOURCES}",
        f'collections.use = ["other"]\n{SOURCES}',
    ],
)
def test_add_collection_extends_any_spelling_of_the_table(tmp_path: Path, body: str):
    path = put(tmp_path, body)
    before = load_definition(path).use

    add_collection(tmp_path, ID)

    assert load_definition(path).use == (*before, ID)
    assert remove_collection(tmp_path, ID) is True
    assert load_definition(path).use == before


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("body", [SOURCES, SOURCES.rstrip("\n")])
def test_remove_deletes_the_table_that_add_created(
    tmp_path: Path, body: str, newline: str
):
    body = body.replace("\n", newline)
    path = put(tmp_path, body)
    before = tomllib.loads(body)

    add_collection(tmp_path, ID)
    add_collection(tmp_path, OTHER)

    assert load_definition(path).use == (ID, OTHER)
    survives(path, body)

    assert remove_collection(tmp_path, OTHER) is True
    assert remove_collection(tmp_path, ID) is True
    assert tomllib.loads(path.read_text()) == before
    survives(path, body)


@pytest.mark.parametrize(
    ("use", "name"),
    [("[]", "docs"), ('["mine"]', "mine"), (f'["{ID}"]', "mine")],
)
def test_add_collection_leaves_a_listed_collection_alone(
    tmp_path: Path, use: str, name: str
):
    body = f"{SOURCES}\n[collections]\nuse = {use}\n"
    path = put(tmp_path, body)

    add_collection(tmp_path, ID, name=name)

    assert path.read_bytes() == body.encode()
    load_definition(path)


def test_removing_an_id_never_added_changes_nothing(tmp_path: Path):
    path = put(tmp_path, SOURCES)

    assert remove_collection(tmp_path, ID) is False
    assert path.read_bytes() == SOURCES.encode()


def test_removing_the_last_entry_keeps_a_file_with_sources(tmp_path: Path):
    path = put(tmp_path, f'{SOURCES}\n[collections]\nuse = ["{ID}"]\n')

    assert remove_collection(tmp_path, ID) is True

    assert load_definition(path).entries == ("docs",)
    assert "[collections]" not in path.read_text()


@pytest.mark.parametrize(
    "body",
    [
        f'version = 2\n[collections]\nuse = ["{ID}"]\n\n# about docs\n'
        '[sources.docs]\ntype = "files"\npath = "."\n',
        f'{SOURCES}\n[collections] # why\nuse = ["{ID}"]\n',
        f'{SOURCES}\n[collections]\n# why\nuse = ["{ID}"]\n',
        f'collections = {{ use = ["{ID}"] }} # why\n{SOURCES}',
        f'{SOURCES}\n[collections]\nuse = [\n  "{ID}", # why\n]\n',
        f'{SOURCES}\n[collections]\nuse = [\n  # why\n  "{ID}"\n]\n',
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_table_holding_a_comment_is_kept(tmp_path: Path, body: str, newline: str):
    body = body.replace("\n", newline)
    path = put(tmp_path, body)

    assert remove_collection(tmp_path, ID) is True

    assert load_definition(path).entries == ("docs",)
    assert tomllib.loads(path.read_text())["collections"] == {"use": []}
    edited = path.read_bytes().decode()
    assert re.findall(r"#[^\r\n]*", edited) == re.findall(r"#[^\r\n]*", body)


@pytest.mark.parametrize(
    "use",
    [
        f'[\n  "other",\n  "{ID}", # why\n]',
        f'[\n  "{ID}", # why\n  "other",\n]',
        f'[\n  "other",\n  "{ID}" # why\n]',
    ],
)
def test_a_comment_beside_a_removed_entry_survives(tmp_path: Path, use: str):
    path = put(tmp_path, f"version = 2\n[collections]\nuse = {use}\n")

    assert remove_collection(tmp_path, ID) is True

    assert load_definition(path).use == ("other",)
    assert "# why" in path.read_text()


def test_a_lone_carriage_return_is_refused_in_version_2(tmp_path: Path):
    path = put(tmp_path, SOURCES.replace("\n", "\r"))

    with pytest.raises(WorkspaceSelectionError, match="carriage return") as excinfo:
        load_definition(path)

    assert str(path) in str(excinfo.value)


def test_version_1_still_reads_lone_carriage_returns(tmp_path: Path):
    path = put(tmp_path, VALID.replace("\n", "\r"))

    assert read_definition(path) == ("indexed-docs",)


@pytest.mark.parametrize(
    "use",
    [
        f'["{ID}", "other"]',
        f'["other", "{ID}",]',
        f'[\n  "{ID}",\n  "other",\n]',
        f'[\n  "other", # why\n  "{ID}"\n]',
        f'["{ID}", "other", \'{ID}\']',
    ],
)
def test_remove_collection_handles_hand_written_arrays(tmp_path: Path, use: str):
    path = put(tmp_path, f"version = 2\n[collections]\nuse = {use}\n")

    assert remove_collection(tmp_path, ID) is True

    assert load_definition(path).use == ("other",)


def test_removing_the_last_entry_deletes_a_file_without_sources(tmp_path: Path):
    path = put(tmp_path, f'version = 2\n[collections]\nuse = ["{ID}"]\n')

    assert remove_collection(tmp_path, ID) is True

    assert not path.exists()


def test_an_edit_that_would_change_more_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    body = f'{SOURCES}\n[collections]\nuse = ["mine"]\n'
    path = put(tmp_path, body)
    monkeypatch.setattr(tomlkit, "dumps", lambda _document: "version = 2\n")

    with pytest.raises(WorkspaceSelectionError, match=f"add '{ID}' .*by hand"):
        add_collection(tmp_path, ID)
    assert path.read_bytes() == body.encode()

    put(
        tmp_path,
        f'version = 2\n[collections]\nuse = ["{ID}"]\n[sources.d]\n'
        'type = "files"\npath = "."\n',
    )
    with pytest.raises(WorkspaceSelectionError, match=f"remove '{ID}' .*by hand"):
        remove_collection(tmp_path, ID)


@pytest.mark.parametrize("action", ["add", "remove"])
@pytest.mark.parametrize("version", [1, 2])
def test_a_definition_write_that_dies_leaves_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, version: int
) -> None:
    path = tmp_path / SELECTION_FILENAME
    before = f'version = {version}\n[collections]\nuse = ["{"a" * 32}", "docs"]\n'
    path.write_text(before)

    def die(source: object, target: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", die)

    with pytest.raises(OSError, match="disk full"):
        if action == "add":
            add_collection(tmp_path, "b" * 32)
        else:
            remove_collection(tmp_path, "a" * 32)

    assert path.read_text() == before
    assert [item.name for item in tmp_path.iterdir()] == [SELECTION_FILENAME]


@pytest.mark.skipif(os.name != "posix", reason="modes and symlinks")
@pytest.mark.parametrize("version", [1, 2])
def test_a_definition_write_keeps_the_mode_and_the_symlink(
    tmp_path: Path, version: int
) -> None:
    shared = tmp_path / "dotfiles" / "indexed.toml"
    shared.parent.mkdir()
    shared.write_text(f'version = {version}\n[collections]\nuse = ["docs"]\n')
    shared.chmod(0o640)
    root = tmp_path / "repo"
    root.mkdir()
    (root / SELECTION_FILENAME).symlink_to(shared)

    add_collection(root, "b" * 32)

    assert (root / SELECTION_FILENAME).is_symlink()
    assert shared.stat().st_mode & 0o777 == 0o640
    assert load_definition(shared).use == ("docs", "b" * 32)


@pytest.mark.parametrize("blocked", ["open", "replace"])
def test_a_definition_that_cannot_be_replaced_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    """A directory without write permission, or a bind-mounted file."""
    path = tmp_path / SELECTION_FILENAME
    path.write_text('version = 2\n[collections]\nuse = ["docs"]\n')

    def refuse_replace(source: object, target: object) -> None:
        raise OSError(errno.EBUSY, "Device or resource busy")

    def refuse_unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    if blocked == "replace":
        monkeypatch.setattr(os, "replace", refuse_replace)
    else:
        monkeypatch.setattr(Path, "unlink", refuse_unlink)

    add_collection(tmp_path, "b" * 32)

    assert load_definition(path).use == ("docs", "b" * 32)
    assert [item.name for item in tmp_path.iterdir()] == [SELECTION_FILENAME]


@pytest.mark.parametrize("version", [1, 2])
def test_a_read_only_definition_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    path = tmp_path / SELECTION_FILENAME
    before = f'version = {version}\n[collections]\nuse = ["docs"]\n'
    path.write_text(before)
    # Root may write any file, so the answer is stubbed and not the mode.
    monkeypatch.setattr(os, "access", lambda item, mode: Path(item) != path)

    with pytest.raises(PermissionError, match=SELECTION_FILENAME):
        add_collection(tmp_path, "b" * 32)

    assert path.read_text() == before
