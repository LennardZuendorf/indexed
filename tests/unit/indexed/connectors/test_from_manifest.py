"""Unit tests for connector ``from_manifest`` (foundation/8a).

Each connector rebuilds its reader/converter for an incremental update from the
stored manifest. These tests pin the new logic in isolation: the incremental
date-filter query (including the R6.5 empty-query fix), the in-memory overlay
keys (R3 — never persisted), and the files change-tracking path. The
``from_config`` tail is stubbed for cloud sources (it is covered elsewhere and
needs live credentials).
"""

import json
import types

import pytest

from indexed.config import ConfigurationError
from indexed.protocols import ConnectorRun, Manifest


class _FakeConfigService:
    """Records set_overlay calls; stands in for ConfigService."""

    def __init__(self) -> None:
        self.overlays: dict = {}

    def set_overlay(self, dot_path: str, value) -> None:
        self.overlays[dot_path] = value


def _manifest(reader: dict) -> Manifest:
    return Manifest.from_disk(
        {
            "collectionName": "c",
            "createdTime": "2026-07-01T00:00:00+00:00",
            "updatedTime": "2026-07-07T00:00:00+00:00",
            "lastModifiedDocumentTime": "2026-07-05T09:15:00+00:00",
            "numberOfDocuments": 3,
            "numberOfChunks": 30,
            "reader": reader,
            "indexers": [{"name": "faiss-flat-l2"}],
        }
    )


# cutoff = lastModifiedDocumentTime - 1 day = 2026-07-04
_CUTOFF = "2026-07-04"


# --- files ---------------------------------------------------------------------


def _sorted_excluded_dirs(details: dict) -> dict:
    """Normalize the one order-unstable key so whole-block equality is meaningful.

    ``excludedDirs`` is persisted from a ``frozenset`` (set iteration order); every
    other key is a scalar or an order-preserving list.
    """
    normalized = dict(details)
    normalized["excludedDirs"] = sorted(normalized.get("excludedDirs") or [])
    return normalized


def test_files_from_manifest_builds_reader_and_hooks(tmp_path):
    from indexed.connectors.files.connector import FileSystemConnector
    from indexed.connectors.files.files_document_reader import FilesDocumentReader

    (tmp_path / "doc.md").write_text("hello world")
    manifest = _manifest(
        {
            "type": "localFiles",
            "basePath": str(tmp_path),
            "includePatterns": ["*"],
            "failFast": False,
            "respectGitignore": True,
        }
    )

    run = FileSystemConnector.from_manifest(
        manifest, object(), storage_path=str(tmp_path)
    )

    assert isinstance(run, ConnectorRun)
    assert isinstance(run.reader, FilesDocumentReader)
    assert run.converter is not None
    assert run.deletions == []  # no prior state.json → nothing deleted
    assert callable(run.post_run)


def test_files_from_manifest_propagates_non_default_reader_settings(tmp_path):
    """NON-default reader settings must flow into the rebuilt reader, not default.

    The prior test used only defaults, so it couldn't distinguish "propagated"
    from "defaulted". Here every asserted value differs from the connector's
    default (include ``["*"]``, ``failFast=False``, ``respectGitignore=True``).
    ``includePatterns`` is normalized by ``FileSystemConfig`` (``*.md`` is not
    valid regex, so ``fnmatch.translate`` is used only to confirm it is a
    parseable glob) — the original pattern text is what's stored, so we assert
    against ``["*.md"]`` unchanged to test propagation, not the normalizer.
    """
    from indexed.connectors.files.connector import FileSystemConnector
    from indexed.connectors.files.files_document_reader import FilesDocumentReader

    (tmp_path / "doc.md").write_text("hello world")
    manifest = _manifest(
        {
            "type": "localFiles",
            "basePath": str(tmp_path),
            "includePatterns": ["*.md"],
            "failFast": True,
            "respectGitignore": False,
        }
    )

    run = FileSystemConnector.from_manifest(
        manifest, object(), storage_path=str(tmp_path)
    )

    assert isinstance(run.reader, FilesDocumentReader)
    assert run.reader.include_patterns == ["*.md"]
    assert run.reader.include_patterns != ["*"]  # not the default
    assert run.reader.fail_fast is True
    assert run.reader._respect_gitignore is False


def test_files_from_manifest_missing_base_path_raises_configuration_error(tmp_path):
    """A manifest missing 'basePath' must raise a mapped IndexedError, not an
    unmapped KeyError."""
    from indexed.connectors.files.connector import FileSystemConnector

    manifest = _manifest({"type": "localFiles", "includePatterns": ["*"]})

    with pytest.raises(ConfigurationError):
        FileSystemConnector.from_manifest(
            manifest, object(), storage_path=str(tmp_path)
        )


def test_files_from_manifest_with_change_state_scopes_and_persists(tmp_path):
    """WITH-prior-state branch: deletions + specific_files scoping + post_run save.

    Seed a content-hash state over two files, then modify one and delete the
    other. ``from_manifest`` must return the deleted file in ``deletions``, scope
    the reader to the changed file via ``specific_files``, and expose a
    ``post_run`` hook that rewrites ``state.json`` to the new reality.
    """
    from indexed.connectors.files.connector import FileSystemConnector
    from indexed.connectors.files.files_document_reader import FilesDocumentReader

    source = tmp_path / "src"
    source.mkdir()
    (source / "a.txt").write_text("version one")
    (source / "b.txt").write_text("to be deleted")
    storage = tmp_path / "coll"
    storage.mkdir()

    # Seed a content-hash state snapshot of both files at storage/state.json.
    seed = FileSystemConnector(path=str(source), change_tracking="content_hash")
    seed.save_state(str(storage))
    assert (storage / "state.json").exists()

    # Mutate the tree: a.txt changes, b.txt is deleted.
    (source / "a.txt").write_text("version two — different content")
    (source / "b.txt").unlink()

    manifest = _manifest(
        {
            "type": "localFiles",
            "basePath": str(source),
            "changeTracking": "content_hash",
        }
    )

    run = FileSystemConnector.from_manifest(
        manifest, object(), storage_path=str(storage)
    )

    # Deleted file surfaces as a deletion (relative path == document id).
    assert run.deletions == ["b.txt"]
    # Reader is scoped to the changed file only.
    assert isinstance(run.reader, FilesDocumentReader)
    assert run.reader.specific_files is not None
    assert any(p.endswith("a.txt") for p in run.reader.specific_files)
    assert not any(p.endswith("b.txt") for p in run.reader.specific_files)

    # post_run persists updated state: b.txt gone, a.txt still tracked.
    assert callable(run.post_run)
    run.post_run()
    new_state = json.loads((storage / "state.json").read_text())
    assert "a.txt" in new_state["file_hashes"]
    assert "b.txt" not in new_state["file_hashes"]


def test_files_manifest_reader_block_round_trips_every_persisted_setting(tmp_path):
    """Every setting the files connector accepts must survive create → update.

    The block is compared whole (minus set ordering) so a key that is written by
    ``get_reader_details`` but never read by ``from_manifest`` — or the reverse —
    fails here instead of silently reverting to a default on the next update.
    """
    from indexed.connectors.files.connector import FileSystemConnector

    (tmp_path / "a.py").write_text("print('hi')\n")
    connector = FileSystemConnector(
        path=str(tmp_path),
        include_patterns=["*.py"],
        fail_fast=True,
        change_tracking="mtime",
        ocr_enabled=False,
        table_structure=False,
        code_chunking=False,
        max_chunk_tokens=128,
        excluded_dirs=["build"],
        respect_gitignore=False,
    )
    stored = connector.reader.get_reader_details()

    # Literal create → manifest.json → update path: dump the block core would
    # write, re-read it from disk, then rebuild as ``index update`` does.
    manifest_path = tmp_path / "coll" / "manifest.json"
    manifest_path.parent.mkdir()
    manifest_path.write_text(json.dumps(_manifest(stored).to_disk()))
    reloaded = Manifest.from_disk(json.loads(manifest_path.read_text()))
    run = FileSystemConnector.from_manifest(
        reloaded, object(), storage_path=str(manifest_path.parent)
    )

    restored = run.reader.get_reader_details()
    assert _sorted_excluded_dirs(restored) == _sorted_excluded_dirs(stored)
    # Named assertions keep the failure legible when the block does drift.
    assert restored["changeTracking"] == "mtime"
    assert restored["codeChunking"] is False
    assert restored["ocr"] is False
    assert restored["tableStructure"] is False
    assert restored["maxChunkTokens"] == 128


def test_files_from_manifest_honours_stored_change_strategy(tmp_path):
    """An explicit strategy must be used on update, not fall back to ``auto``.

    ``none`` is the discriminating case: with no prior change of any kind it
    re-reads every file, whereas ``auto`` (content-hash in this non-git tmp dir)
    scopes to zero files. Pre-fix, ``changeTracking`` was never persisted, so
    ``none`` silently became ``auto`` and this run returned no files.
    """
    from indexed.connectors.files.connector import FileSystemConnector
    from indexed.connectors.files.files_document_reader import FilesDocumentReader

    source = tmp_path / "src"
    source.mkdir()
    (source / "a.txt").write_text("stable content")
    storage = tmp_path / "coll"
    storage.mkdir()
    FileSystemConnector(path=str(source), change_tracking="content_hash").save_state(
        str(storage)
    )

    none_run = FileSystemConnector.from_manifest(
        _manifest(
            {
                "type": "localFiles",
                "basePath": str(source),
                "changeTracking": "none",
            }
        ),
        object(),
        storage_path=str(storage),
    )
    assert none_run.reader.get_reader_details()["changeTracking"] == "none"
    assert isinstance(none_run.reader, FilesDocumentReader)
    assert none_run.reader.specific_files == [str(source / "a.txt")]

    hash_run = FileSystemConnector.from_manifest(
        _manifest(
            {
                "type": "localFiles",
                "basePath": str(source),
                "changeTracking": "content_hash",
            }
        ),
        object(),
        storage_path=str(storage),
    )
    assert hash_run.reader.get_reader_details()["changeTracking"] == "content_hash"
    assert isinstance(hash_run.reader, FilesDocumentReader)
    assert hash_run.reader.specific_files == []


def test_files_content_hash_survives_reload_in_git_repository(tmp_path, monkeypatch):
    """Explicit hashing remains distinct from auto in a Git repository."""
    import subprocess

    from indexed.connectors.files.connector import FileSystemConnector

    for name in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_PREFIX",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_CONFIG",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    ):
        monkeypatch.delenv(name, raising=False)

    source = tmp_path / "src"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    (source / "a.txt").write_text("committed content")
    subprocess.run(["git", "-C", str(source), "add", "a.txt"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    (source / "a.txt").write_text("indexed modified content")
    storage = tmp_path / "coll"
    storage.mkdir()
    connector = FileSystemConnector(path=str(source), change_tracking="content_hash")
    connector.save_state(str(storage))
    manifest_path = storage / "manifest.json"
    manifest_path.write_text(
        json.dumps(_manifest(connector.reader.get_reader_details()).to_disk())
    )
    manifest = Manifest.from_disk(json.loads(manifest_path.read_text()))
    restored = FileSystemConnector.from_manifest(
        manifest, object(), storage_path=str(storage)
    )
    auto = FileSystemConnector.from_manifest(
        _manifest(
            {"type": "localFiles", "basePath": str(source), "changeTracking": "auto"}
        ),
        object(),
        storage_path=str(storage),
    )
    assert restored.reader.specific_files == []
    assert auto.reader.specific_files == [str(source / "a.txt")]


# --- the chunker generation stamp ----------------------------------------------
#
# A chunking change leaves every file's bytes, mtime and git status untouched,
# so change tracking reports "nothing changed" and `index update` replays the
# chunks the OLD chunker produced. The state therefore records which chunker
# generation built it; a mismatch re-reads the whole tree once.


def _seed_state(storage, source, *, chunker_version):
    """Write a state.json built by *chunker_version* (``None`` = legacy file)."""
    from indexed.connectors.files.connector import FileSystemConnector

    FileSystemConnector(path=str(source), change_tracking="content_hash").save_state(
        str(storage)
    )
    path = storage / "state.json"
    state = json.loads(path.read_text())
    if chunker_version is None:
        state.pop("chunker_version", None)
    else:
        state["chunker_version"] = chunker_version
    path.write_text(json.dumps(state))


def test_files_from_manifest_rereads_everything_after_a_chunker_change(tmp_path):
    """A collection built by another chunker must be re-chunked, not skipped.

    Same file, same bytes, same change-tracking state — only the chunker
    generation differs. Pre-fix the reader was scoped to ``[]`` (nothing
    changed), so the stale chunks survived the upgrade forever.
    """
    from indexed.connectors.files.connector import FileSystemConnector

    source = tmp_path / "src"
    source.mkdir()
    (source / "stable.py").write_text("print('unchanged')\n")
    storage = tmp_path / "coll"
    storage.mkdir()
    _seed_state(storage, source, chunker_version=0)

    run = FileSystemConnector.from_manifest(
        _manifest({"type": "localFiles", "basePath": str(source)}),
        object(),
        storage_path=str(storage),
    )

    # ``None`` means "no scoping" — every file is read (and so re-chunked).
    assert run.reader.specific_files is None


def test_files_from_manifest_keeps_scoping_when_the_chunker_is_unchanged(tmp_path):
    """The stamp must not disable change tracking: same generation stays incremental."""
    from indexed.connectors.files.connector import FileSystemConnector
    from indexed.parsing.version import CHUNKER_VERSION

    source = tmp_path / "src"
    source.mkdir()
    (source / "stable.py").write_text("print('unchanged')\n")
    storage = tmp_path / "coll"
    storage.mkdir()
    _seed_state(storage, source, chunker_version=CHUNKER_VERSION)

    run = FileSystemConnector.from_manifest(
        _manifest({"type": "localFiles", "basePath": str(source)}),
        object(),
        storage_path=str(storage),
    )

    assert run.reader.specific_files == []


def test_files_legacy_state_without_a_stamp_triggers_the_heal(tmp_path):
    """Every collection built before the stamp existed must heal on its next update."""
    from indexed.connectors.files.connector import FileSystemConnector

    source = tmp_path / "src"
    source.mkdir()
    (source / "stable.py").write_text("print('unchanged')\n")
    storage = tmp_path / "coll"
    storage.mkdir()
    _seed_state(storage, source, chunker_version=None)

    run = FileSystemConnector.from_manifest(
        _manifest({"type": "localFiles", "basePath": str(source)}),
        object(),
        storage_path=str(storage),
    )

    assert run.reader.specific_files is None


def test_files_from_manifest_stamps_the_chunker_generation_after_the_heal(tmp_path):
    """post_run records the generation, so the next update is incremental again."""
    from indexed.connectors.files.connector import FileSystemConnector
    from indexed.parsing.version import CHUNKER_VERSION

    source = tmp_path / "src"
    source.mkdir()
    (source / "stable.py").write_text("print('unchanged')\n")
    storage = tmp_path / "coll"
    storage.mkdir()
    _seed_state(storage, source, chunker_version=0)

    run = FileSystemConnector.from_manifest(
        _manifest({"type": "localFiles", "basePath": str(source)}),
        object(),
        storage_path=str(storage),
    )
    run.post_run()

    state = json.loads((storage / "state.json").read_text())
    assert state["chunker_version"] == CHUNKER_VERSION


# --- jira ----------------------------------------------------------------------


def test_jira_cloud_from_manifest_query_and_overlays(monkeypatch):
    from indexed.connectors.jira.connector import JiraCloudConnector

    sentinel = types.SimpleNamespace(reader="R", converter="C", sync="S")
    monkeypatch.setattr(
        JiraCloudConnector,
        "from_config",
        classmethod(lambda cls, cs: sentinel),
    )
    cs = _FakeConfigService()
    manifest = _manifest(
        {
            "type": "jiraCloud",
            "baseUrl": "https://acme.atlassian.net",
            "query": "project = ENG",
        }
    )

    run = JiraCloudConnector.from_manifest(manifest, cs, storage_path="/x")

    assert run.reader == "R" and run.converter == "C" and run.sync == "S"
    assert run.deletions == [] and run.post_run is None
    assert cs.overlays["sources.jira.url"] == "https://acme.atlassian.net"
    # The stored query as it is: partial sync compares stamps, no date cutoff.
    assert cs.overlays["sources.jira.query"] == "project = ENG"


def test_jira_from_manifest_without_a_stored_query(monkeypatch):
    from indexed.connectors.jira.connector import JiraConnector

    monkeypatch.setattr(
        JiraConnector,
        "from_config",
        classmethod(
            lambda cls, cs: types.SimpleNamespace(reader="R", converter="C", sync="S")
        ),
    )
    cs = _FakeConfigService()
    manifest = _manifest(
        {"type": "jira", "baseUrl": "https://jira.example.com", "query": ""}
    )

    with pytest.raises(ConfigurationError, match="missing 'query'"):
        JiraConnector.from_manifest(manifest, cs, storage_path="/x")

    assert cs.overlays == {}


def test_jira_from_manifest_missing_base_url_raises_configuration_error(monkeypatch):
    """A manifest missing 'baseUrl' must raise a mapped IndexedError, not an
    unmapped KeyError."""
    from indexed.connectors.jira.connector import JiraConnector

    monkeypatch.setattr(
        JiraConnector,
        "from_config",
        classmethod(lambda cls, cs: types.SimpleNamespace(reader="R", converter="C")),
    )
    cs = _FakeConfigService()
    manifest = _manifest({"type": "jira", "query": "project = FOO"})

    with pytest.raises(ConfigurationError):
        JiraConnector.from_manifest(manifest, cs, storage_path="/x")


# --- confluence ----------------------------------------------------------------


_CONFLUENCE_SOURCES = [
    ("confluence", "ConfluenceConnector", "https://c.example.com"),
    ("confluence", "ConfluenceCloudConnector", "https://acme.atlassian.net"),
]


def test_confluence_cloud_from_manifest_query_and_overlays(monkeypatch):
    from indexed.connectors.confluence.connector import ConfluenceCloudConnector

    monkeypatch.setattr(
        ConfluenceCloudConnector,
        "from_config",
        classmethod(
            lambda cls, cs: types.SimpleNamespace(reader="R", converter="C", sync="S")
        ),
    )
    cs = _FakeConfigService()
    manifest = _manifest(
        {
            "type": "confluenceCloud",
            "baseUrl": "https://acme.atlassian.net/wiki",
            "query": "space = DOCS",
            "readAllComments": False,
        }
    )

    run = ConfluenceCloudConnector.from_manifest(manifest, cs, storage_path="/x")

    # Partial sync lists the whole stored query; no date cutoff.
    assert cs.overlays["sources.confluence.query"] == "space = DOCS"
    assert run.sync == "S"
    assert cs.overlays["sources.confluence.read_all_comments"] is False


def test_confluence_from_manifest_missing_base_url_raises_configuration_error(
    monkeypatch,
):
    """A manifest missing 'baseUrl' must raise a mapped IndexedError, not an
    unmapped KeyError."""
    from indexed.connectors.confluence.connector import ConfluenceConnector

    monkeypatch.setattr(
        ConfluenceConnector,
        "from_config",
        classmethod(
            lambda cls, cs: types.SimpleNamespace(reader="R", converter="C", sync="S")
        ),
    )
    cs = _FakeConfigService()
    manifest = _manifest({"type": "confluence", "query": "space = DOCS"})

    with pytest.raises(ConfigurationError):
        ConfluenceConnector.from_manifest(manifest, cs, storage_path="/x")


@pytest.mark.parametrize(
    "cls_name, url",
    [(c, u) for s, c, u in _CONFLUENCE_SOURCES],
)
def test_confluence_replays_the_manifest_over_a_conflicting_config(
    tmp_path, monkeypatch, cls_name, url
):
    """A later setting must not narrow the selection: the sync would delete."""
    from indexed.config import ConfigService
    from indexed.connectors.confluence import connector as module

    (tmp_path / ".indexed").mkdir()
    (tmp_path / ".indexed" / "config.toml").write_text(
        "[sources.confluence]\n"
        'url = "https://other.atlassian.net"\n'
        'query = "space = OTHER"\n'
        "read_all_comments = true\n"
        "include_attachments = true\n"
    )
    monkeypatch.setenv("INDEXED__SOURCES__CONFLUENCE__QUERY", "space = ENVIRONMENT")
    monkeypatch.setenv("CONF_TOKEN", "t")
    monkeypatch.setenv("ATLASSIAN_TOKEN", "t")
    monkeypatch.setenv("ATLASSIAN_EMAIL", "a@b.c")
    monkeypatch.chdir(tmp_path)
    stored = {
        "type": "confluence",
        "baseUrl": url,
        "query": "type=page AND (space = DOCS)",
        "readAllComments": False,
        "includeAttachments": False,
    }

    run = getattr(module, cls_name).from_manifest(
        _manifest(stored), ConfigService(workspace=tmp_path), storage_path="/x"
    )

    details = run.reader.get_reader_details()
    assert {k: details[k] for k in stored if k != "type"} == {
        k: v for k, v in stored.items() if k != "type"
    }


@pytest.mark.parametrize("query", [None, ""])
def test_confluence_manifest_without_a_query_is_refused(query):
    from indexed.connectors.confluence.connector import ConfluenceConnector

    manifest = _manifest(
        {"type": "confluence", "baseUrl": "https://c.example.com", "query": query}
    )

    with pytest.raises(ConfigurationError, match="query"):
        ConfluenceConnector.from_manifest(
            manifest, _FakeConfigService(), storage_path="/x"
        )


# --- outline -------------------------------------------------------------------


def test_outline_from_manifest_overlays_and_sync(monkeypatch):
    from indexed.connectors.outline.connector import OutlineConnector

    monkeypatch.setattr(
        OutlineConnector,
        "from_config",
        classmethod(
            lambda cls, cs: types.SimpleNamespace(reader="R", converter="C", sync="S")
        ),
    )
    cs = _FakeConfigService()
    manifest = _manifest(
        {
            "type": "outline",
            "baseUrl": "https://outline.acme.com",
            "collectionIds": ["c1"],
            "batchSize": 25,
            "includeAttachments": True,
            "ocrEnabled": False,
            "downloadInlineImages": True,
            "maxConcurrentRequests": 8,
            "maxAttachmentSizeMb": 50,
            "verifySsl": False,
        }
    )

    run = OutlineConnector.from_manifest(manifest, cs, storage_path="/x")
    assert run.sync == "S"

    # Explicit (non-_OPTIONAL_OVERLAYS) overlays.
    assert cs.overlays["sources.outline.url"] == "https://outline.acme.com"
    assert cs.overlays["sources.outline.include_attachments"] is True
    # Every _OPTIONAL_OVERLAYS entry, mapped camelCase → snake_case.
    assert cs.overlays["sources.outline.collection_ids"] == ["c1"]
    assert cs.overlays["sources.outline.batch_size"] == 25
    assert cs.overlays["sources.outline.ocr_enabled"] is False
    assert cs.overlays["sources.outline.download_inline_images"] is True
    assert cs.overlays["sources.outline.max_concurrent_requests"] == 8
    assert cs.overlays["sources.outline.max_attachment_size_mb"] == 50
    assert cs.overlays["sources.outline.verify_ssl"] is False
    # Partial sync decides what to read: no date cutoff.
    assert "sources.outline.modified_since" not in cs.overlays


def test_outline_from_manifest_replays_an_absent_selection():
    from indexed.connectors.outline.connector import OutlineConnector

    cs = _FakeConfigService()
    manifest = _manifest(
        {"type": "outline", "baseUrl": "https://o.acme.com", "collectionIds": None}
    )
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(
            OutlineConnector,
            "from_config",
            classmethod(
                lambda cls, cs: types.SimpleNamespace(reader=1, converter=2, sync=3)
            ),
        )
        OutlineConnector.from_manifest(manifest, cs, storage_path="/x")

    assert cs.overlays["sources.outline.collection_ids"] is None


def test_outline_from_manifest_missing_base_url_raises_configuration_error():
    """A manifest missing 'baseUrl' must raise a mapped IndexedError, not an
    unmapped KeyError."""
    from indexed.connectors.outline.connector import OutlineConnector

    cs = _FakeConfigService()
    manifest = _manifest({"type": "outline", "collectionIds": ["c1"]})

    with pytest.raises(ConfigurationError):
        OutlineConnector.from_manifest(manifest, cs, storage_path="/x")


def test_all_connectors_expose_from_manifest():
    """Every shipped connector gained the from_manifest classmethod."""
    from indexed.connectors.registry import CONNECTOR_REGISTRY

    for connector_cls in CONNECTOR_REGISTRY.values():
        assert hasattr(connector_cls, "from_manifest")
        assert hasattr(connector_cls, "from_config")


# --- the attachment setting -----------------------------------------------------


_ATTACHMENT_SOURCES = [
    ("jira", "JiraConnector", "https://jira.example.com"),
    ("jira", "JiraCloudConnector", "https://acme.atlassian.net"),
    ("confluence", "ConfluenceConnector", "https://c.example.com"),
    ("confluence", "ConfluenceCloudConnector", "https://acme.atlassian.net"),
]


def _rebuild_with_config(tmp_path, monkeypatch, source, cls_name, url, reader):
    """Rebuild over a real config that says the opposite of the stored setting."""
    import importlib

    from indexed.config import ConfigService

    for name, value in {
        "JIRA_TOKEN": "t",
        "CONF_TOKEN": "t",
        "ATLASSIAN_TOKEN": "t",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ATLASSIAN_EMAIL", "a@b.c")
    monkeypatch.chdir(tmp_path)
    config = ConfigService(workspace=tmp_path)
    config.set_overlay(f"sources.{source}.email", "a@b.c")
    config.set_overlay(f"sources.{source}.include_attachments", not reader["_want"])
    stored = {k: v for k, v in reader.items() if k != "_want"}
    module = importlib.import_module(f"indexed.connectors.{source}.connector")
    run = getattr(module, cls_name).from_manifest(
        _manifest({"baseUrl": url, "query": "q", **stored}),
        config,
        storage_path=str(tmp_path),
    )
    return run.reader


@pytest.mark.parametrize("source, cls_name, url", _ATTACHMENT_SOURCES)
@pytest.mark.parametrize("stored", [True, False])
def test_attachment_setting_is_stored_and_replayed(
    tmp_path, monkeypatch, source, cls_name, url, stored
):
    reader = _rebuild_with_config(
        tmp_path,
        monkeypatch,
        source,
        cls_name,
        url,
        {"type": source, "includeAttachments": stored, "_want": stored},
    )

    assert reader.include_attachments is stored
    assert reader.get_reader_details()["includeAttachments"] is stored


@pytest.mark.parametrize("source, cls_name, url", _ATTACHMENT_SOURCES[:2])
@pytest.mark.parametrize("stored", [True, False])
def test_older_jira_manifest_follows_its_fields(
    tmp_path, monkeypatch, source, cls_name, url, stored
):
    fields = "summary,comment,attachment" if stored else "summary,comment"
    reader = _rebuild_with_config(
        tmp_path,
        monkeypatch,
        source,
        cls_name,
        url,
        {"type": source, "fields": fields, "_want": stored},
    )

    assert reader.include_attachments is stored


@pytest.mark.parametrize("source, cls_name, url", _ATTACHMENT_SOURCES[2:])
@pytest.mark.parametrize("configured", [True, False])
def test_older_confluence_manifest_keeps_the_configured_setting(
    tmp_path, monkeypatch, source, cls_name, url, configured
):
    reader = _rebuild_with_config(
        tmp_path,
        monkeypatch,
        source,
        cls_name,
        url,
        {"type": source, "_want": not configured},
    )

    assert reader.include_attachments is configured


@pytest.mark.parametrize("step", ["write_text", "replace"])
def test_a_failed_state_write_keeps_the_old_state_and_no_leftover(
    tmp_path, monkeypatch, step
) -> None:
    from pathlib import Path

    from indexed.connectors.files import connector as module

    source, storage = tmp_path / "source", tmp_path / "storage"
    source.mkdir()
    (source / "a.md").write_text("one")
    connector = module.FileSystemConnector(path=str(source))
    connector.save_state(str(storage))
    old = (storage / "state.json").read_text()
    (source / "a.md").write_text("two")
    write = Path.write_text

    def fail(*args, **kwargs):
        if step == "write_text":
            write(args[0], "{")  # half a file, then a full disk
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(Path if step == "write_text" else module.os, step, fail)
        with pytest.raises(OSError, match="disk full"):
            connector.save_state(str(storage))

    assert [path.name for path in storage.iterdir()] == ["state.json"]
    assert (storage / "state.json").read_text() == old
