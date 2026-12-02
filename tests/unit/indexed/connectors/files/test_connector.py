"""Basic tests for FileSystem connector."""

import tempfile
from pathlib import Path

import pytest
from indexed.connectors.files.connector import FileSystemConnector
from indexed.connectors.files.files_document_reader import FilesDocumentReader
from indexed.protocols import Manifest


pytestmark = pytest.mark.connectors  # Mark all tests in this file as connector tests


def test_filesystem_connector_init():
    """Test FileSystemConnector initialization with minimal config."""
    with tempfile.TemporaryDirectory() as tmpdir:
        connector = FileSystemConnector(path=tmpdir)

        assert connector.connector_type == "localFiles"
        assert isinstance(connector.reader, FilesDocumentReader)
        assert tmpdir in str(connector)


def test_filesystem_connector_with_patterns():
    """Test FileSystemConnector initialization with include/exclude patterns."""
    with tempfile.TemporaryDirectory() as tmpdir:
        connector = FileSystemConnector(
            path=tmpdir,
            include_patterns=[r".*\.md$", r".*\.txt$", r"!.*test.*"],
            fail_fast=True,
        )

        assert isinstance(connector.reader, FilesDocumentReader)
        assert connector.connector_type == "localFiles"
        assert r".*\.md$" in connector._include_patterns
        assert connector._fail_fast is True


def test_filesystem_connector_invalid_path():
    """Test FileSystemConnector raises error for non-existent path."""
    with pytest.raises(ValueError, match="Path does not exist"):
        FileSystemConnector(path="/non/existent/path")


def test_exclude_patterns_prune_the_scan():
    """`exclude_patterns` is honoured, not just stored (CLI `--exclude`)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        (root / "src").mkdir()
        (root / "src" / "keep.py").write_text("keep")
        (root / ".worktrees" / "wt-1").mkdir(parents=True)
        (root / ".worktrees" / "wt-1" / "copy.py").write_text("copy")

        connector = FileSystemConnector(path=tmpdir, exclude_patterns=[r"\.worktrees/"])

        paths = [Path(p).name for p in connector.reader._iter_file_paths()]
        assert paths == ["keep.py"]


def test_exclude_patterns_are_persisted_for_update():
    """The reader block carries the pattern, so `from_manifest` can replay it."""
    with tempfile.TemporaryDirectory() as tmpdir:
        connector = FileSystemConnector(path=tmpdir, exclude_patterns=[r"\.worktrees/"])

        reader_block = connector.reader.get_reader_details()
        assert reader_block["excludePatterns"] == [r"\.worktrees/"]


def test_exclude_patterns_round_trip_through_a_manifest():
    """A rebuilt connector excludes the same tree an `update` would scan."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        (root / "src").mkdir()
        (root / "src" / "keep.py").write_text("keep")
        (root / "build" / "out").mkdir(parents=True)
        (root / "build" / "out" / "artifact.py").write_text("artifact")

        connector = FileSystemConnector(path=tmpdir, exclude_patterns=["build/"])
        manifest = Manifest.from_disk(
            {
                "collectionName": "c",
                "updatedTime": "2026-12-02T00:00:00Z",
                "lastModifiedDocumentTime": "2026-12-02T00:00:00Z",
                "numberOfDocuments": 0,
                "numberOfChunks": 0,
                "reader": connector.reader.get_reader_details(),
                "indexers": [],
            }
        )

        run = FileSystemConnector.from_manifest(manifest, object(), storage_path=tmpdir)

        paths = [Path(p).name for p in run.reader._iter_file_paths()]  # type: ignore[attr-defined]
        assert paths == ["keep.py"]


def test_filesystem_connector_config_spec():
    """Test FileSystemConnector.config_spec() returns correct specification."""
    spec = FileSystemConnector.config_spec()

    # Verify path is required
    assert spec["path"]["type"] == "str"
    assert spec["path"]["required"] is True
    assert spec["path"]["secret"] is False

    # Verify include_patterns is optional with default
    assert spec["include_patterns"]["type"] == "list"
    assert spec["include_patterns"]["required"] is False
    assert spec["include_patterns"]["default"] == ["*"]

    # Verify fail_fast is optional with default
    assert spec["fail_fast"]["type"] == "bool"
    assert spec["fail_fast"]["required"] is False
    assert spec["fail_fast"]["default"] is False


def test_filesystem_connector_repr():
    """Test FileSystemConnector string representation."""
    with tempfile.TemporaryDirectory() as tmpdir:
        connector = FileSystemConnector(
            path=tmpdir, include_patterns=[r".*\.md$", r"!.*test.*"]
        )

        repr_str = str(connector)
        assert "FileSystemConnector" in repr_str
        assert tmpdir in repr_str
        # Note: backslashes are escaped in the string representation
        assert r".*\.md$" in repr_str or ".*\\\\.md$" in repr_str


def test_filesystem_connector_properties():
    """Test FileSystemConnector reader and converter properties."""
    with tempfile.TemporaryDirectory() as tmpdir:
        connector = FileSystemConnector(path=tmpdir)

        # Test reader property
        reader = connector.reader
        assert isinstance(reader, FilesDocumentReader)
        assert reader is connector._reader  # Same instance

        # Test converter property
        converter = connector.converter
        assert converter is connector._converter  # Same instance

        # Test connector_type property
        assert connector.connector_type == "localFiles"


class _FakeConfigService:
    """Configuration port for reader settings and active storage forwarding."""

    def __init__(self, cfg):
        from pathlib import Path
        from types import SimpleNamespace

        self._cfg = cfg
        self.resolver = SimpleNamespace(
            resolve_root=lambda _mode: Path(cfg.path) / "active-store"
        )

    def resolve_storage_mode(self):
        return "local"

    def register(self, config_class, *, path: str) -> None:
        self.registered = (config_class, path)

    def bind(self):
        return self

    def get(self, config_class):
        return self._cfg


def test_from_config_threads_change_tracking_and_code_chunking(tmp_path):
    """``from_config`` must carry every FileSystemConfig field to the reader.

    ``code_chunking`` stopped at the connector constructor (never reaching the
    parser) and ``change_tracking`` was never persisted to the manifest, so both
    were dead config keys. This pins the config → reader → manifest path.
    """
    from typing import Any, cast

    from indexed.connectors.files.schema import FileSystemConfig

    cfg = FileSystemConfig(
        path=str(tmp_path), change_tracking="mtime", code_chunking=False
    )
    (tmp_path / "note.txt").write_text("source")
    storage = tmp_path / "active-store"
    storage.mkdir()
    (storage / "index.txt").write_text("internal storage")
    connector = FileSystemConnector.from_config(cast(Any, _FakeConfigService(cfg)))

    details = connector.reader.get_reader_details()
    assert details["changeTracking"] == "mtime"
    assert details["codeChunking"] is False
    assert list(connector.reader._iter_file_paths()) == [str(tmp_path / "note.txt")]


def test_disappeared_source_never_becomes_deletions(tmp_path):
    import shutil

    source = tmp_path / "source"
    source.mkdir()
    (source / "kept.txt").write_text("keep")
    connector = FileSystemConnector(path=str(source), change_tracking="content_hash")
    state = connector.build_state()
    shutil.rmtree(source)

    with pytest.raises(OSError):
        connector.get_changes(state)


def test_source_disappearing_during_enumeration_aborts(tmp_path, monkeypatch):
    import os
    import shutil
    from indexed.connectors.files import files_document_reader

    source = tmp_path / "source"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "kept.txt").write_text("keep")
    connector = FileSystemConnector(path=str(source), change_tracking="content_hash")
    state = connector.build_state()
    walk = os.walk

    def disappearing_walk(*args, **kwargs):
        for item in walk(*args, **kwargs):
            yield item
            shutil.rmtree(source)

    monkeypatch.setattr(files_document_reader.os, "walk", disappearing_walk)
    with pytest.raises(FileNotFoundError):
        connector.get_changes(state)


def test_non_directory_source_refuses_to_enumerate(tmp_path):
    """A file as source must raise, never walk to an empty index.

    An empty walk would classify every indexed document as deleted and empty
    the collection, so the path is validated before any enumeration.
    """
    source_file = tmp_path / "note.txt"
    source_file.write_text("hello")
    connector = FileSystemConnector(path=str(source_file))

    with pytest.raises(NotADirectoryError) as excinfo:
        connector.get_changes()

    assert str(excinfo.value) == connector.reader.base_path
    assert connector.reader.base_path == str(source_file.resolve())


def test_source_replaced_during_enumeration_aborts(tmp_path, monkeypatch):
    """A tree swapped mid-walk must raise, not diff two different trees.

    Renaming the source and recreating the path keeps it valid while changing
    the inode, so a reader that only compared paths would return a list of the
    old tree and the change tracker would diff it against the new one.
    """
    import os
    from indexed.connectors.files import files_document_reader

    source = tmp_path / "source"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "kept.txt").write_text("keep")
    connector = FileSystemConnector(path=str(source), change_tracking="content_hash")
    state = connector.build_state()
    walk = os.walk

    def replaced_walk(*args, **kwargs):
        yield from walk(*args, **kwargs)
        source.rename(tmp_path / "moved")
        source.mkdir()

    monkeypatch.setattr(files_document_reader.os, "walk", replaced_walk)

    with pytest.raises(OSError, match="changed during enumeration") as excinfo:
        connector.get_changes(state)

    # The guard, not an incidental "path vanished" failure.
    assert not isinstance(excinfo.value, FileNotFoundError)
    assert connector.reader.base_path in str(excinfo.value)
