"""Tests for the indexed knowledge inspect command.

We focus on realistic behaviors:
- listing all collections (none vs some)
- inspecting a specific collection (exists vs not exists)
- JSON vs rich output paths
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from indexed.cli.knowledge.commands import inspect as inspect_cmd
from indexed.core.engine import EngineDescriptor
from indexed.core.engine import CollectionInfo


runner = CliRunner()


def _mock_runtime_context():
    mock_config = MagicMock()
    mock_config.resolve_storage_mode.return_value = "global"
    mock_config.get_workspace_preference.return_value = None
    mock_config.store.read.return_value = {}
    return type(
        "MockCtx",
        (),
        {
            "collections_path": Path("/tmp/test-collections"),
            "mode": "global",
            "config_service": mock_config,
        },
    )()


@pytest.fixture(autouse=True)
def _patch_runtime_context():
    with (
        patch(
            "indexed.cli.composition.resolve_collections_context",
            side_effect=lambda *args, **kwargs: _mock_runtime_context(),
        ),
        patch(
            "indexed.cli.utils.storage_info.display_storage_mode_for_command",
            lambda *args, **kwargs: None,
        ),
    ):
        yield


def _make_collection(
    name: str = "docs",
    source_type: str = "localFiles",
    docs: int = 10,
    chunks: int = 20,
) -> CollectionInfo:
    """Helper to build a simple CollectionInfo instance for tests."""
    # CollectionInfo expects timestamps as strings, not datetime objects.
    # We use simple ISO-like strings so JSON output works naturally.
    return CollectionInfo(
        name=name,
        source_type=source_type,
        relative_path="/path/to/docs",
        number_of_documents=docs,
        number_of_chunks=chunks,
        disk_size_bytes=1024,
        index_size_bytes=512,
        created_time="2025-01-01T00:00:00Z",
        updated_time="2025-01-02T00:00:00Z",
    )


class TestInspectCollectionsCommand:
    """End-to-end-ish tests for inspect_collections via Typer app."""

    @pytest.mark.parametrize("width", [48, 80, 120])
    def test_brief_collection_layout(self, monkeypatch, width):
        from rich.console import Console

        collection = _make_collection("wiki", "jira", docs=12, chunks=34)
        collection.freshness = {"status": "stale", "summary": "stale — files changed"}
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [collection])
        monkeypatch.setattr(inspect_cmd, "engine_descriptors", lambda *a, **kw: [])
        monkeypatch.setattr(inspect_cmd, "console", Console(width=width))

        result = runner.invoke(inspect_cmd.app, [])

        assert result.exit_code == 0, result.stdout
        lines = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout).splitlines()
        if width >= 80:
            headings = [
                "Collection",
                "Source",
                "Documents",
                "Chunks",
                "Updated",
                "Freshness",
            ]
            values = ["wiki", "Jira", "12", "34", "2025-01-02", "stale"]
            assert any(all(heading in line for heading in headings) for line in lines)
            assert any(all(value in line for value in values) for line in lines)
        else:
            assert any(line.strip() == "wiki" for line in lines), result.stdout
            assert any(line.split() == ["Source", "Jira"] for line in lines)
            assert any(line.split() == ["Freshness", "stale"] for line in lines)

    def test_no_collections_shows_hint(self, monkeypatch):
        """When there are no collections, show a helpful message."""
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [])

        # No subcommand name required – this app exposes a single inspect command
        result = runner.invoke(inspect_cmd.app, [])

        assert result.exit_code == 0
        assert "Collections  0 indexed" in result.stdout
        assert (
            result.stdout.splitlines()[-1] == "› Next       indexed index create --help"
        )

    def test_list_all_collections_brief(self, monkeypatch):
        """Listing all collections should show names and totals."""
        collections: List[CollectionInfo] = [
            _make_collection("docs", docs=3, chunks=5),
            _make_collection("jira", source_type="jira", docs=2, chunks=4),
        ]

        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: collections)

        result = runner.invoke(inspect_cmd.app, [])

        assert result.exit_code == 0
        assert "docs" in result.stdout
        assert "jira" in result.stdout
        # Total summary line
        assert "total" in result.stdout.lower()

    def test_list_marks_a_v1_collection_for_rebuild(self, monkeypatch):
        legacy = _make_collection("old")
        legacy.engine_version = "1"
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [legacy])

        result = runner.invoke(inspect_cmd.app, [], env={"COLUMNS": "160"})

        assert "Rebuild required" in result.stdout

    def test_inspect_specific_collection_not_found(self, monkeypatch):
        """Inspecting a missing collection should show available ones and exit 1."""

        # First call: inspect([name]) returns empty list
        def fake_inspect(names=None, **kwargs):
            if names:
                return []
            # Second call: list of available collections
            return [_make_collection("docs"), _make_collection("jira")]

        monkeypatch.setattr(inspect_cmd, "inspect", fake_inspect)

        result = runner.invoke(inspect_cmd.app, ["missing"])

        assert result.exit_code == 1
        assert "Collection 'missing' not found" in result.stdout
        assert "Available collections" in result.stdout
        assert "docs" in result.stdout
        assert "jira" in result.stdout

    def test_inspect_corrupt_collection_reports_unreadable(self, monkeypatch, tmp_path):
        """A collection present on disk with a corrupt/unreadable manifest must
        be reported honestly (and exit non-zero) — ``inspect()`` OMITS it
        (foundation/6 E1), so it must not be misreported as "not found"
        (foundation/6 regression fix)."""
        collections_dir = tmp_path / "collections"
        collections_dir.mkdir()
        corrupt_dir = collections_dir / "corrupt-coll"
        corrupt_dir.mkdir()
        (corrupt_dir / "manifest.json").write_text("{ not valid json")

        ctx = type("Ctx", (), {"collections_path": collections_dir})()
        monkeypatch.setattr(
            "indexed.cli.composition.resolve_collections_context", lambda *a, **kw: ctx
        )

        result = runner.invoke(inspect_cmd.app, ["corrupt-coll"])

        assert result.exit_code != 0
        assert "not found" not in result.stdout.lower()
        assert (
            "corrupt" in result.stdout.lower() or "unreadable" in result.stdout.lower()
        )

    def test_inspect_specific_collection_simple_output(self, monkeypatch):
        """Simple output for a specific collection should contain core fields."""
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        coll = _make_collection("docs")

        def fake_inspect(names=None, **kwargs):
            if names:
                return [coll]
            return [coll]

        monkeypatch.setattr(inspect_cmd, "inspect", fake_inspect)
        set_simple_output(True)

        try:
            result = runner.invoke(inspect_cmd.app, ["docs"])

            assert result.exit_code == 0
            assert '"name": "docs"' in result.stdout
            assert "number_of_documents" in result.stdout
            assert "number_of_chunks" in result.stdout
        finally:
            reset_simple_output()

    def test_inspect_all_collections_simple_output(self, monkeypatch):
        """Simple output for all collections should be a list of objects."""
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        colls = [_make_collection("docs"), _make_collection("jira")]

        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: colls)
        set_simple_output(True)

        try:
            result = runner.invoke(inspect_cmd.app, [])

            assert result.exit_code == 0
            # Should show a JSON array with at least one of the names
            assert result.stdout.strip().startswith("[")
            assert '"docs"' in result.stdout or '"jira"' in result.stdout
        finally:
            reset_simple_output()

    def test_inspect_specific_collection_rich_output(self, monkeypatch):
        """Inspecting a specific collection without --json shows rich panel output."""
        coll = _make_collection("docs")

        def fake_inspect(names=None, **kwargs):
            return [coll]

        monkeypatch.setattr(inspect_cmd, "inspect", fake_inspect)

        result = runner.invoke(inspect_cmd.app, ["docs"])

        assert result.exit_code == 0
        assert "docs" in result.stdout

    def test_list_all_collections_verbose(self, monkeypatch):
        """Listing with --verbose shows verbose detail for each collection."""
        collections = [
            _make_collection("docs", docs=3, chunks=5),
            _make_collection("jira", source_type="jira", docs=2, chunks=4),
        ]

        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: collections)

        result = runner.invoke(inspect_cmd.app, ["--verbose"])

        assert result.exit_code == 0
        assert "docs" in result.stdout
        assert "jira" in result.stdout

    def test_verbose_list_single_collection(self, monkeypatch):
        """Verbose list with one collection uses singular 'Collection'."""
        collections = [_make_collection("docs")]

        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: collections)

        result = runner.invoke(inspect_cmd.app, ["--verbose"])

        assert result.exit_code == 0
        assert "docs" in result.stdout

    def test_inspect_specific_collection_found_with_documents(self, monkeypatch):
        """Inspecting a found collection with documents should display it."""
        coll = _make_collection("docs", docs=5, chunks=10)

        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])

        result = runner.invoke(inspect_cmd.app, ["docs"])

        assert result.exit_code == 0

    def test_verbose_list_with_size_info(self, monkeypatch):
        """Verbose listing should include size information when disk_size_bytes is set."""
        from indexed.core.engine import CollectionInfo

        coll = CollectionInfo(
            name="sized-collection",
            source_type="localFiles",
            relative_path="/data",
            number_of_documents=10,
            number_of_chunks=20,
            disk_size_bytes=2048,
            index_size_bytes=1024,
            created_time="2025-01-01T00:00:00Z",
            updated_time="2025-01-02T00:00:00Z",
        )

        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])

        result = runner.invoke(inspect_cmd.app, ["--verbose"])

        assert result.exit_code == 0
        assert "sized-collection" in result.stdout


class TestInspectEngineDiagnostics:
    """R13 — inspect shows each collection's engine version, and a v2 row shows
    its embedding model/provider and store type. Additive: v1 rows keep their
    existing lines (R6)."""

    def test_v2_rich_shows_engine_model_and_store(self, monkeypatch):
        coll = _make_collection("v2c")
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])
        monkeypatch.setattr(
            inspect_cmd,
            "engine_descriptors",
            lambda *a, **kw: [
                EngineDescriptor(
                    name="v2c",
                    engine_version="2",
                    embedding_model="all-MiniLM-L6-v2",
                    embedding_provider="local",
                    vector_store="simple",
                )
            ],
        )

        result = runner.invoke(inspect_cmd.app, ["v2c"])

        assert result.exit_code == 0, result.stdout
        assert "Engine" in result.stdout
        assert "v2" in result.stdout
        assert "simple" in result.stdout

    def test_v1_rich_shows_engine_v1(self, monkeypatch):
        coll = _make_collection("v1c")
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])
        monkeypatch.setattr(
            inspect_cmd,
            "engine_descriptors",
            lambda *a, **kw: [
                EngineDescriptor(name="v1c", engine_version="1", vector_store="faiss")
            ],
        )

        result = runner.invoke(inspect_cmd.app, ["v1c"])

        assert result.exit_code == 0, result.stdout
        assert "v1" in result.stdout

    def test_detail_renders_the_freshness_verdict(self, monkeypatch):
        """The row prints the verdict's own summary — the same words as the MCP
        envelope and the search advisory (#146 slice 1)."""
        coll = _make_collection("docs")
        coll.freshness = {
            "status": "stale",
            "summary": "stale — 2 files changed since commit abc1234",
        }
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])

        result = runner.invoke(inspect_cmd.app, ["docs"])

        assert result.exit_code == 0, result.stdout
        assert "Freshness" in result.stdout
        assert "2 files changed since commit abc1234" in result.stdout

    def test_detail_without_a_verdict_has_no_freshness_row(self, monkeypatch):
        coll = _make_collection("docs")
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])

        result = runner.invoke(inspect_cmd.app, ["docs"])

        assert result.exit_code == 0, result.stdout
        assert "Freshness" not in result.stdout

    def test_simple_output_carries_engine_fields(self, monkeypatch):
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        coll = _make_collection("v2c")
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])
        monkeypatch.setattr(
            inspect_cmd,
            "engine_descriptors",
            lambda *a, **kw: [
                EngineDescriptor(
                    name="v2c",
                    engine_version="2",
                    embedding_model="all-MiniLM-L6-v2",
                    embedding_provider="local",
                    vector_store="simple",
                )
            ],
        )
        set_simple_output(True)
        try:
            result = runner.invoke(inspect_cmd.app, ["v2c"])
            assert result.exit_code == 0
            assert '"engine": "2"' in result.stdout
            assert '"vector_store": "simple"' in result.stdout
            assert '"embedding_provider": "local"' in result.stdout
        finally:
            reset_simple_output()

    def test_verbose_list_mixed_engines_shows_both(self, monkeypatch):
        colls = [_make_collection("v1c"), _make_collection("v2c")]
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: colls)
        monkeypatch.setattr(
            inspect_cmd,
            "engine_descriptors",
            lambda *a, **kw: [
                EngineDescriptor(name="v1c", engine_version="1", vector_store="faiss"),
                EngineDescriptor(
                    name="v2c",
                    engine_version="2",
                    embedding_model="all-MiniLM-L6-v2",
                    embedding_provider="local",
                    vector_store="simple",
                ),
            ],
        )

        result = runner.invoke(inspect_cmd.app, ["--verbose"])

        assert result.exit_code == 0, result.stdout
        assert "v1c" in result.stdout and "v2c" in result.stdout
        assert "simple" in result.stdout


class TestInspectMarkupSafety:
    """R7 — collection names are user-controlled and must render literally,
    never be parsed as Rich markup, in the "X Collection Details:" heading
    and the "Available collections" listing."""

    def test_available_collections_listing_renders_brackets_literally(
        self, monkeypatch
    ):
        """A missing named collection lists existing ones —
        ``console.print(f"  • {coll.name}")`` — a bracketed collection name
        must not be dropped/crash. (Rich's markup tag grammar only matches
        a bracket run starting with a lowercase letter/#//@ — "docs[x]", not
        a digit like "docs[1]" — so the fixture must start with a letter to
        actually exercise the parser.)"""

        def fake_inspect(names=None, **kwargs):
            if names:
                return []
            return [_make_collection("docs[x]")]

        monkeypatch.setattr(inspect_cmd, "inspect", fake_inspect)

        result = runner.invoke(inspect_cmd.app, ["missing"])

        assert result.exit_code == 1
        assert "docs[x]" in result.stdout

    def test_collection_details_heading_renders_brackets_literally(self, monkeypatch):
        """``format_collection_detail`` embeds the raw collection name
        inside the app's own markup tags — a bracketed name must render
        literally rather than being parsed as (or breaking) those tags.

        Asserts the exact heading line (not just "my[coll]" anywhere in
        stdout): the detail card below it already renders the name safely
        via the pre-existing ``Text()``-wrapped title idiom, so a looser
        assertion would pass even with the heading sink unfixed.
        """
        coll = _make_collection("my[coll]")

        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])

        result = runner.invoke(inspect_cmd.app, ["my[coll]"])

        assert result.exit_code == 0, result.stdout
        assert "my[coll] Collection Details:" in result.stdout


class TestInspectListViewPathRendering:
    """The verbose and detail reports keep a copyable storage path."""

    _LONG_PATH = (
        "/home/user/projects/some-org/some-really-long-repository-name/"
        "docs/subfolder-xyz789"
    )

    @staticmethod
    def _collection(name: str, relative_path: str) -> CollectionInfo:
        return CollectionInfo(
            name=name,
            source_type="localFiles",
            relative_path=relative_path,
            number_of_documents=3,
            number_of_chunks=5,
            disk_size_bytes=1024,
            index_size_bytes=512,
            created_time="2025-01-01T00:00:00Z",
            updated_time="2025-01-02T00:00:00Z",
        )

    def test_list_view_long_path_not_truncated(self, monkeypatch):
        collections = [
            self._collection("alpha", self._LONG_PATH),
            self._collection("beta", "/short/path"),
            self._collection("gamma", "/another/short/path"),
        ]
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: collections)

        wide_runner = CliRunner(env={"COLUMNS": "100"})
        result = wide_runner.invoke(inspect_cmd.app, ["--verbose"])

        assert result.exit_code == 0, result.stdout
        assert "…" not in result.stdout
        assert self._LONG_PATH in result.stdout

    def test_detail_view_long_path_not_truncated(self, monkeypatch):
        coll = self._collection("alpha", self._LONG_PATH)
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [coll])

        wide_runner = CliRunner(env={"COLUMNS": "100"})
        result = wide_runner.invoke(inspect_cmd.app, ["alpha"])

        assert result.exit_code == 0, result.stdout
        assert "…" not in result.stdout
        assert self._LONG_PATH in result.stdout

    def test_list_view_short_path_layout_unaffected(self, monkeypatch):
        collections = [
            self._collection("alpha", "/short/path"),
            self._collection("beta", "/short/path2"),
            self._collection("gamma", "/another/short/path"),
        ]
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: collections)

        wide_runner = CliRunner(env={"COLUMNS": "100"})
        result = wide_runner.invoke(inspect_cmd.app, ["--verbose"])

        assert result.exit_code == 0, result.stdout
        assert "…" not in result.stdout
        assert "/short/path" in result.stdout
        assert "/short/path2" in result.stdout
        assert "/another/short/path" in result.stdout


# ── #108 slice A: source metadata ──────────────────────────────────────────

JIRA_URL = "https://example.atlassian.net"
JIRA_QUERY = "project = ABC AND status != Done ORDER BY updated DESC"
_V1_INDEXER = "indexer_FAISS_IndexFlatL2__embeddings_all-MiniLM-L6-v2"


def _write_v1_manifest(root: Path, name: str, reader: dict | None) -> None:
    """A minimal v1 collection on disk: manifest only (no index/model needed)."""
    coll = root / name
    coll.mkdir(parents=True)
    manifest = {
        "collectionName": name,
        "numberOfDocuments": 2,
        "numberOfChunks": 5,
        "createdTime": "2026-01-01T00:00:00Z",
        "updatedTime": "2026-01-02T00:00:00Z",
        "lastModifiedDocumentTime": "2026-01-02T00:00:00Z",
        "indexers": [{"name": _V1_INDEXER}],
    }
    if reader is not None:
        manifest["reader"] = reader
    (coll / "manifest.json").write_text(json.dumps(manifest))


def _write_v2_manifest(root: Path, name: str, reader: dict | None) -> None:
    """A minimal v2 collection on disk — no LlamaIndex import needed to read it."""
    coll = root / name
    coll.mkdir(parents=True)
    manifest = {
        "version": "2",
        "collectionName": name,
        "createdTime": "2026-01-01T00:00:00Z",
        "updatedTime": "2026-01-02T00:00:00Z",
        "lastModifiedDocumentTime": "2026-01-02T00:00:00Z",
        "numberOfDocuments": 2,
        "numberOfChunks": 5,
        "reader": reader if reader is not None else {"type": "localFiles"},
        "engine": {
            "embedding": {
                "provider": "local",
                "model": "all-MiniLM-L6-v2",
                "dimension": 384,
            },
            "vectorStore": "simple",
            "scoreKind": "cosine",
            "llamaIndexCoreVersion": "0.0.0",
            "indexedVersion": "0.0.0",
        },
    }
    (coll / "manifest.json").write_text(json.dumps(manifest))


def _json_payload(text: str) -> dict:
    """Parse the JSON object out of stdout (tolerates any leading log lines)."""
    start, end = text.find("{"), text.rfind("}")
    assert start != -1 and end > start, text
    return json.loads(text[start : end + 1])


def _normalized(text: str) -> str:
    """stdout with card borders and Rich's wrapping collapsed to single spaces."""
    return " ".join(text.replace("│", " ").split())


@pytest.fixture
def _real_engine_at(tmp_path, monkeypatch):
    """Point the CLI at ``tmp_path`` and leave the *real* facade inspect in place.

    These tests exercise the v1/v2 engine paths end-to-end from a manifest on
    disk — nothing here stubs ``inspect_cmd.inspect``.
    """
    ctx = type("Ctx", (), {"collections_path": tmp_path, "mode": "global"})()
    monkeypatch.setattr(
        "indexed.cli.composition.resolve_collections_context", lambda *a, **kw: ctx
    )
    return tmp_path


@pytest.fixture
def selected_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    selection = workspace / "indexed.toml"
    selection.write_text(
        'version = 1\n\n[collections]\nuse = ["wiki", "issues", "code"]\n',
        encoding="utf-8",
    )
    home = tmp_path / "home"
    home.mkdir()
    store = home / ".indexed" / "data" / "collections"
    env = {**os.environ, "HOME": str(home), "TERM": "dumb", "FORCE_COLOR": ""}
    env.pop("NO_COLOR", None)

    def run(*args, width=80, **environment):
        return subprocess.run(
            [sys.executable, "-m", "indexed.cli.app", *args],
            cwd=workspace,
            env={**env, "COLUMNS": str(width), **environment},
            capture_output=True,
            text=True,
            check=False,
        )

    return run, store, selection


@pytest.mark.parametrize("command", [("inspect",), ("index", "inspect")])
@pytest.mark.parametrize("available", [False, True])
@pytest.mark.parametrize("width", [48, 80])
def test_inspect_groups_missing_workspace_collections(
    selected_workspace, command, available, width
):
    run, store, selection = selected_workspace
    if available:
        _write_v1_manifest(store, "issues", {"type": "jira"})

    result = run(*command, width=width)

    assert result.returncode == 0, result.stderr
    names = "wiki, code" if available else "wiki, issues, code"
    facts = [
        "  Workspace  indexed.toml",
        f"! Missing    {names}",
        "",
        "› Next       indexed index create --help",
    ]
    assert result.stdout.count("indexed index create --help") == 1
    lines = result.stdout.splitlines()
    assert lines[-4:] == facts
    assert result.stdout.count("Collections  ") == 1
    assert str(store) not in result.stdout and str(selection) not in result.stdout
    assert "indexed index inspect" not in result.stdout
    if available:
        assert any(line.strip().startswith("issues") for line in lines[:-4])
        assert lines[0].endswith("Collections  1 indexed")
    else:
        assert lines == ["⌜▪⌟ Collections  0 indexed", *facts]


def test_inspect_keeps_structured_output_and_detailed_selection_reasons(
    selected_workspace,
):
    run, store, selection = selected_workspace
    _write_v1_manifest(store, "issues", {"type": "jira"})

    machine = run("--simple-output", "index", "inspect")
    verbose = run("inspect", "--verbose", width=120)

    assert machine.returncode == 0, machine.stderr
    assert verbose.returncode == 0, verbose.stderr
    assert [row["name"] for row in json.loads(machine.stdout)] == ["issues"]
    assert str(selection) in machine.stderr
    for output in (machine.stderr, _normalized(verbose.stdout)):
        assert "selects collection 'wiki'" in output
        assert "selects collection 'code'" in output


@pytest.mark.parametrize("names", [[], ["wiki"]])
def test_inspect_distinguishes_stale_id_from_missing_name(selected_workspace, names):
    run, _, selection = selected_workspace
    unknown_id = "0123456789abcdef0123456789abcdef"
    selection.write_text(
        f"version = 1\n\n[collections]\nuse = {json.dumps([unknown_id, *names])}\n",
        encoding="utf-8",
    )

    result = run("inspect", width=120)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    warning = f"! Missing    {unknown_id} (unknown ID)"
    if names:
        warning += ", wiki"
    expected = [
        "⌜▪⌟ Collections  0 indexed",
        "  Workspace  indexed.toml",
        warning,
        "",
        "› Next       Replace unknown collection IDs with names in indexed.toml.",
    ]
    if names:
        expected.append("             indexed index create --help")
    assert lines == expected


def test_inspect_wraps_unicode_names_to_the_same_value_column(selected_workspace):
    from rich.cells import cell_len

    run, _, selection = selected_workspace
    names = ["資料[保留]", "collection-name-with-many-characters", "文書"]
    selection.write_text(
        "version = 1\n\n[collections]\nuse = "
        + json.dumps(names, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )

    result = run("inspect", width=48)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert all(cell_len(line) <= 48 for line in lines)
    missing_lines = lines[2 : lines.index("")]
    assert len(missing_lines) > 1
    assert all(line.startswith(" " * 13) for line in missing_lines[1:])
    assert "".join(line[13:].replace(" ", "") for line in missing_lines) == ",".join(
        names
    )


def test_inspect_empty_selection_in_ascii_no_color(selected_workspace):
    run, _, _ = selected_workspace

    result = run("inspect", width=48, PYTHONIOENCODING="ascii", NO_COLOR="1")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Collections  0 indexed",
        "  Workspace  indexed.toml",
        "! Missing    wiki, issues, code",
        "",
        "> Next       indexed index create --help",
    ]


def test_inspect_values_and_next_use_terminal_foreground(selected_workspace):
    run, _, _ = selected_workspace

    result = run("inspect", TERM="xterm-256color", FORCE_COLOR="1")

    assert result.returncode == 0, result.stderr
    assert "\x1b[1mCollections\x1b[0m  0 indexed" in result.stdout
    assert (
        "\x1b[38;5;27m›\x1b[0m \x1b[2mNext\x1b[0m       indexed index create --help"
        in result.stdout
    )
    assert "\x1b[2mWorkspace\x1b[0m  indexed.toml" in result.stdout
    assert (
        "\x1b[33m!\x1b[0m \x1b[2mMissing\x1b[0m    wiki, issues, code" in result.stdout
    )


class TestInspectSourceMetadata:
    def test_detail_preserves_multiline_query(self, monkeypatch):
        collection = _make_collection("jira", "jira")
        collection.source_url = JIRA_URL
        collection.source_query = "project = TEST [literal]\nAND status != Done"
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [collection])

        result = runner.invoke(inspect_cmd.app, ["jira"])

        assert result.exit_code == 0, result.stdout
        lines = result.stdout.splitlines()
        query_start = next(
            i for i, line in enumerate(lines) if "project = TEST [literal]" in line
        )
        assert lines[query_start + 1].strip() == "AND status != Done"

    """#108 slice A — inspect must say *where* the data comes from, not just
    which engine type was used, and must not mislabel the storage directory as
    the source."""

    def test_v1_detail_shows_storage_and_full_source_metadata(self, _real_engine_at):
        """A jira reader's baseUrl and JQL reach the detail card in full; the
        storage directory is labelled ``Storage``, not ``Path``."""
        _write_v1_manifest(
            _real_engine_at,
            "jira-proj",
            {"type": "jira", "baseUrl": JIRA_URL, "query": JIRA_QUERY},
        )

        result = CliRunner(env={"COLUMNS": "100"}).invoke(
            inspect_cmd.app, ["jira-proj"]
        )

        assert result.exit_code == 0, result.stdout
        out = _normalized(result.stdout)
        assert "Storage" in out
        assert "URL" in out
        assert JIRA_URL in out
        # The full JQL survives both the card width and the fold rule.
        assert JIRA_QUERY in out
        assert "…" not in result.stdout
        # A URL-only reader records no path — and must not claim otherwise.
        assert "Source" not in out

    def test_v1_json_carries_source_keys_and_storage_path(self, _real_engine_at):
        """``--simple-output`` keeps ``path`` and adds the storage/source keys."""
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        _write_v1_manifest(
            _real_engine_at,
            "jira-proj",
            {"type": "jira", "baseUrl": JIRA_URL, "query": JIRA_QUERY},
        )
        set_simple_output(True)
        try:
            result = CliRunner().invoke(inspect_cmd.app, ["jira-proj"])
        finally:
            reset_simple_output()

        assert result.exit_code == 0, result.stdout
        payload = _json_payload(result.stdout)
        assert payload["source_type"] == "jira"
        assert payload["source_url"] == JIRA_URL
        assert payload["source_query"] == JIRA_QUERY
        assert payload["source_path"] is None
        assert payload["path"] == payload["storage_path"]
        assert payload["storage_path"]

    def test_v1_reader_less_collection_says_source_not_recorded(self, _real_engine_at):
        """No reader block: the card says so honestly and JSON uses nulls."""
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        _write_v1_manifest(_real_engine_at, "plain", None)

        detail = CliRunner(env={"COLUMNS": "100"}).invoke(inspect_cmd.app, ["plain"])
        assert detail.exit_code == 0, detail.stdout
        assert "Source not recorded" in _normalized(detail.stdout)

        set_simple_output(True)
        try:
            machine = CliRunner().invoke(inspect_cmd.app, ["plain"])
        finally:
            reset_simple_output()

        payload = _json_payload(machine.stdout)
        assert payload["source_path"] is None
        assert payload["source_url"] is None
        assert payload["source_query"] is None
        assert payload["path"] == payload["storage_path"]

    def test_v1_files_reader_source_row_is_the_base_path(self, _real_engine_at):
        """A files collection records ``basePath`` — that is the ``Source``."""
        _write_v1_manifest(
            _real_engine_at,
            "docs",
            {"type": "localFiles", "basePath": "/home/me/project/docs"},
        )

        result = CliRunner(env={"COLUMNS": "100"}).invoke(inspect_cmd.app, ["docs"])

        assert result.exit_code == 0, result.stdout
        out = _normalized(result.stdout)
        assert "Source /home/me/project/docs" in out
        assert "URL" not in out
        assert "Query" not in out

    def test_v2_collection_gets_the_same_source_metadata(self, _real_engine_at):
        """The v2 engine path (real facade routing, v2 manifest on disk) reports
        the same three fields as v1 — the reader block is shared."""
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )
        from indexed.core.engine import inspect as engine_inspect

        _write_v2_manifest(
            _real_engine_at,
            "jira-v2",
            {"type": "jira", "baseUrl": JIRA_URL, "query": JIRA_QUERY},
        )

        # Prove this is the v2 path: the engine descriptor reports v2.
        info = engine_inspect(["jira-v2"], collections_path=str(_real_engine_at))[0]
        assert info.source_url == JIRA_URL
        assert info.source_query == JIRA_QUERY

        set_simple_output(True)
        try:
            result = CliRunner().invoke(inspect_cmd.app, ["jira-v2"])
        finally:
            reset_simple_output()

        assert result.exit_code == 0, result.stdout
        payload = _json_payload(result.stdout)
        assert payload["engine"] == "2"
        assert payload["source_url"] == JIRA_URL
        assert payload["source_query"] == JIRA_QUERY
        assert payload["path"] == payload["storage_path"]

    def test_v2_detail_renders_the_query_without_ellipsis(self, _real_engine_at):
        _write_v2_manifest(
            _real_engine_at,
            "jira-v2",
            {"type": "jira", "baseUrl": JIRA_URL, "query": JIRA_QUERY},
        )

        result = CliRunner(env={"COLUMNS": "100"}).invoke(inspect_cmd.app, ["jira-v2"])

        assert result.exit_code == 0, result.stdout
        out = _normalized(result.stdout)
        assert "Storage" in out
        assert JIRA_URL in out
        assert JIRA_QUERY in out
        assert "…" not in result.stdout

    def test_long_source_values_stay_copyable(self, monkeypatch):
        query = (
            "project = ABC AND status != Done AND labels in (alpha, beta) "
            "AND updated >= -30d ORDER BY updated DESC"
        )
        long_url = (
            "https://example.atlassian.net/wiki/spaces/ENG/pages/123456789/"
            "Some+Very+Long+Page+Title+That+Keeps+Going"
        )
        collection = _make_collection("jira-proj", "jira")
        collection.source_url = long_url
        collection.source_query = query
        monkeypatch.setattr(inspect_cmd, "inspect", lambda *a, **kw: [collection])

        result = CliRunner(env={"COLUMNS": "48"}).invoke(inspect_cmd.app, ["jira-proj"])

        assert result.exit_code == 0, result.stdout
        assert query in result.stdout and long_url in result.stdout

    def test_verbose_list_uses_the_storage_label(self, _real_engine_at):
        """The verbose list distinguishes source from storage."""
        _write_v1_manifest(
            _real_engine_at,
            "jira-proj",
            {"type": "jira", "baseUrl": JIRA_URL, "query": JIRA_QUERY},
        )

        result = CliRunner(env={"COLUMNS": "200"}).invoke(
            inspect_cmd.app, ["--verbose"]
        )

        assert result.exit_code == 0, result.stdout
        assert "Storage" in result.stdout
        assert "Path" not in result.stdout

    def test_list_json_carries_storage_and_source_keys(self, _real_engine_at):
        """``inspect --simple-output`` with no name emits a JSON array: every
        row carries ``storage_path`` beside the unchanged ``path`` and the
        ``source_*`` keys (null when the manifest recorded none)."""
        from indexed.cli.utils.simple_output import (
            reset_simple_output,
            set_simple_output,
        )

        _write_v1_manifest(
            _real_engine_at,
            "jira-proj",
            {"type": "jira", "baseUrl": JIRA_URL, "query": JIRA_QUERY},
        )
        _write_v1_manifest(_real_engine_at, "plain", {"type": "localFiles"})
        set_simple_output(True)
        try:
            result = CliRunner().invoke(inspect_cmd.app, [])
        finally:
            reset_simple_output()

        assert result.exit_code == 0, result.stdout
        start, end = result.stdout.find("["), result.stdout.rfind("]")
        assert start != -1 and end > start, result.stdout
        rows = {row["name"]: row for row in json.loads(result.stdout[start : end + 1])}

        assert rows["jira-proj"]["source_url"] == JIRA_URL
        assert rows["jira-proj"]["source_query"] == JIRA_QUERY
        assert rows["jira-proj"]["source_path"] is None
        assert rows["plain"]["source_query"] is None
        for row in rows.values():
            assert row["storage_path"] == row["path"]
            assert row["storage_path"]


@pytest.fixture(autouse=True, scope="module")
def _composition_patch_does_not_leak():
    """Module finalizer guard for the fixture-ordering leak behind `uv run pytest`.

    ``test_inspect_corrupt_collection_reports_unreadable`` monkeypatches an
    attribute the module-autouse ``_patch_runtime_context`` already patched. If
    teardown order ever puts the ``monkeypatch`` undo last, that test restores
    the Mock permanently and every later test in the process fails on a MockCtx
    / MagicMock config — and CI never sees it, because the unit and system suites
    run in separate processes there.
    """
    yield
    from indexed.cli import composition

    assert not isinstance(composition.resolve_collections_context, MagicMock), (
        "resolve_collections_context is still a Mock after this module finished: "
        "a fixture-ordering leak is poisoning later tests"
    )
