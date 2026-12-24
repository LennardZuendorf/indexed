"""The facade reads and writes ``indexed init`` needs (#476 slice 2)."""

import json
import subprocess
from pathlib import Path

import pytest

from indexed.config.checkout_generations import (
    CheckoutRepositoryError,
    initialize_checkout,
)
from indexed.core import engine
from indexed.core.errors import LegacyCollectionError
from tests.conftest import seed_v2_collection

NAME = "code"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("one")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "seed")
    return path


def _manifest(path: Path, reader: dict, documents: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "manifest.json").write_text(
        json.dumps({"reader": reader, "numberOfDocuments": documents})
    )


@pytest.fixture
def managed(tmp_path: Path) -> tuple[Path, Path]:
    """A repository and a collection managed for its checkout."""
    repo = _repo(tmp_path / "repo")
    store = tmp_path / "store"
    _manifest(store / NAME, {"basePath": str(repo), "note": "logical"}, 1)

    def build(context, target: Path, previous: Path | None) -> dict:
        _manifest(target, {"basePath": str(context.root), "note": "version"}, 2)
        return {}

    initialize_checkout(repo, store / NAME, build)
    return repo, store


def test_source_reader_reads_a_collection_and_frees_an_unused_name(tmp_path: Path):
    seed_v2_collection(tmp_path, NAME, documents=[{"id": "a", "text": "x"}])

    reader = engine.source_reader(NAME, str(tmp_path))

    assert reader is not None and reader["type"] == "localFiles"
    assert engine.source_reader("free", str(tmp_path)) is None


def test_source_reader_refuses_a_retired_collection(tmp_path: Path):
    _manifest(tmp_path / NAME, {"type": "localFiles"}, 1)

    with pytest.raises(LegacyCollectionError):
        engine.source_reader(NAME, str(tmp_path))


def test_an_unmanaged_collection_has_no_checkout_version(tmp_path: Path):
    _manifest(tmp_path / NAME, {}, 1)

    assert engine.checkout_source(NAME, str(tmp_path), workspace=tmp_path) is None


def test_checkout_source_reports_this_checkouts_version(managed: tuple[Path, Path]):
    repo, store = managed

    def held() -> dict:
        found = engine.checkout_source(NAME, str(store), workspace=repo)
        assert found is not None
        return found

    active = held()
    assert (active["state"], active["documents"]) == ("active", 2)
    assert (active["source_path"], active["reader"]["note"]) == (".", "version")

    (repo / "a.txt").write_text("two")
    assert held()["state"] == "stale"

    _git(repo, "switch", "-qc", "topic")
    missing = held()
    assert (missing["state"], missing["documents"]) == ("missing", 1)
    assert missing["reader"]["note"] == "logical"


def test_checkout_source_refuses_another_repository(
    managed: tuple[Path, Path], tmp_path: Path
):
    _, store = managed
    other = _repo(tmp_path / "other")

    with pytest.raises(CheckoutRepositoryError, match="different repository"):
        engine.checkout_source(NAME, str(store), workspace=other)


@pytest.mark.parametrize("fails", [False, True])
def test_changed_reader_keeps_the_options_only_on_success(tmp_path: Path, fails: bool):
    _manifest(tmp_path / NAME, {"excludePatterns": [], "basePath": "/x"}, 1)
    path = tmp_path / NAME / "manifest.json"
    original = path.read_bytes()

    def change() -> None:
        with engine.changed_reader(NAME, str(tmp_path), {"excludePatterns": ["a"]}):
            assert json.loads(path.read_text())["reader"]["excludePatterns"] == ["a"]
            if fails:
                raise RuntimeError("build failed")

    if fails:
        with pytest.raises(RuntimeError):
            change()
        assert path.read_bytes() == original
    else:
        change()
        reader = json.loads(path.read_text())["reader"]
        assert reader == {"excludePatterns": ["a"], "basePath": "/x"}
    assert [p.name for p in (tmp_path / NAME).iterdir()] == ["manifest.json"]
