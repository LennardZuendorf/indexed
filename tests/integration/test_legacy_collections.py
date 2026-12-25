"""Drive the CLI over data an older indexed left: v1 and upgraded collections."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from shlex import split

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from tests.conftest import model_available
from tests.integration._v1_store import copy_v1, fingerprint

runner = CliRunner()

pytestmark = pytest.mark.skipif(
    not model_available(),
    reason="Embedding model not cached (requires all-MiniLM-L6-v2)",
)

NEEDLE_QUERY = "The frangible pin secures the pump"


def _invoke(*args: str):
    return runner.invoke(app, ["--local", "--log-level", "ERROR", *args])


def _json(*args: str):
    result = _invoke("--simple-output", *args)
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _text(result) -> str:
    """Everything the user was told, without the terminal's line breaks."""
    return "".join(f"{result.output} {result.exception or ''}".split())


@pytest.fixture
def source(local_workspace) -> Path:
    path = local_workspace.root / "source"
    path.mkdir()
    (path / "pump.md").write_text(NEEDLE_QUERY + ".")
    return path


def test_the_remedy_for_a_v1_collection_works(local_workspace, source: Path) -> None:
    name = "old docs"
    directory = copy_v1(name, local_workspace.collections_dir, source)
    before = fingerprint(directory)
    create = ("index", "create", "files", "--path", str(source))

    row = _json("index", "inspect", name)
    remedy = row["migration_required"]
    assert row["engine"] == "1"
    for command in (
        ("index", "search", "pin", "--collection", name),
        ("index", "update", name),
        ("index", "remove", name, "--force"),
        (*create, "--collection", name, "--force"),
    ):
        refused = _invoke(*command)
        assert refused.exit_code == 1, refused.output
        assert "".join(remedy.split()) in _text(refused)
    assert fingerprint(directory) == before

    # Do what the message says, word for word.
    found = re.search(r"Move '(.+?)' to a folder outside '(.+?)', .*`(.+)`", remedy)
    assert found is not None
    moved, store, command = found.groups()
    kept = local_workspace.root / "kept"
    assert not kept.is_relative_to(store)
    shutil.move(moved, kept)
    program, *arguments = split(command.replace("<source>", "files"))
    assert program == "indexed"
    built = runner.invoke(app, [*arguments, "--path", str(source)])
    assert built.exit_code == 0, built.output

    hits = _json("index", "search", NEEDLE_QUERY, "--collection", name)["documents"]
    assert [doc["id"] for doc in hits] == ["pump.md"]
    assert fingerprint(kept) == before


def _upgraded(store: Path, source: Path, *, live: bool) -> Path:
    """A v2 collection as the removed upgrade published it, with its backup."""
    name = "upgraded"
    created = _invoke(
        "index", "create", "files", "--collection", name, "--path", str(source)
    )
    assert created.exit_code == 0, created.output
    manifest = store / name / "manifest.json"
    raw = json.loads(manifest.read_text())
    raw["legacyMigration"] = {
        "backupSha256": "a" * 64,
        "stagedSha256": "b" * 64,
        "trackerSha256": "c" * 64,
        "liveScope": live,
        "fromSource": False,
    }
    manifest.write_text(json.dumps(raw))
    copy_v1(f"{name}.v1-backup", store, source)
    return store / name


@pytest.mark.parametrize("live", [True, False])
def test_an_upgraded_collection_keeps_working(
    local_workspace, source: Path, live: bool
) -> None:
    store = local_workspace.collections_dir
    collection = _upgraded(store, source, live=live)
    backup = fingerprint(store / "upgraded.v1-backup")

    assert [row["name"] for row in _json("index", "inspect")] == ["upgraded"]
    payload = _json("index", "search", NEEDLE_QUERY)
    assert payload["collection_errors"] == []
    (document,) = payload["documents"]
    assert (document["collection"], document["id"]) == ("upgraded", "pump.md")
    expanded = _json("index", "expand", "--json", document["hits"][0]["ref"])
    assert "frangible" in json.dumps(expanded)

    (source / "pump.md").unlink()
    updated = _invoke("index", "update", "upgraded")
    documents = json.loads((collection / "manifest.json").read_text())[
        "numberOfDocuments"
    ]
    if live:
        assert updated.exit_code == 0, updated.output
        assert documents == 0
        # The mark survives the update, so the scope is checked next time too.
        raw = json.loads((collection / "manifest.json").read_text())
        assert raw["legacyMigration"]["liveScope"] is True
    else:
        assert updated.exit_code == 1
        assert "isamigratedsnapshot" in _text(updated)
        assert documents == 1
    assert fingerprint(store / "upgraded.v1-backup") == backup


@pytest.mark.parametrize("command", ["migrate", "index migrate", "storage migrate"])
def test_the_migrate_commands_are_gone(command: str) -> None:
    result = runner.invoke(app, [*command.split(), "--help"])
    assert result.exit_code == 2
