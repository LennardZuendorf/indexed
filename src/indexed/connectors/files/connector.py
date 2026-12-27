"""FileSystem connector for indexing local files.

This connector wraps the FilesDocumentReader (backed by indexed-parsing) and
FilesDocumentConverter to provide a standardized BaseConnector interface.
It also exposes change-tracking methods for incremental indexing.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import ClassVar, List, Literal

from loguru import logger

from indexed.config import ConfigService, ConfigurationError
from indexed.parsing.version import CHUNKER_VERSION
from indexed.protocols import ConnectorMetadata, ConnectorRun, Manifest

from .change_tracker import ChangeTracker, FileChange, IndexState
from .files_document_converter import FilesDocumentConverter
from .files_document_reader import FilesDocumentReader, default_storage_roots
from .schema import FileSystemConfig


class FileSystemConnector:
    """Connector for local file system documents.

    Discovers and indexes files from a local directory, supporting various
    file formats through the indexed-parsing module (Docling + tree-sitter).

    Attributes:
        reader: FilesDocumentReader instance for discovering and reading files
        converter: FilesDocumentConverter instance for format conversion
    """

    META: ClassVar[ConnectorMetadata] = ConnectorMetadata(
        name="files",
        display_name="Local Files",
        description="Index documents from local filesystem",
        config_class=FileSystemConfig,
        version="2.0.0",
        min_core_version="1.0.0",
        example="indexed index create --type files --name docs",
    )

    def __init__(
        self,
        path: str,
        include_patterns: List[str] | None = None,
        fail_fast: bool = False,
        *,
        change_tracking: Literal[
            "auto", "git", "content_hash", "mtime", "none"
        ] = "auto",
        ocr_enabled: bool = True,
        table_structure: bool = True,
        code_chunking: bool = True,
        max_chunk_tokens: int = 512,
        excluded_dirs: List[str] | None = None,
        respect_gitignore: bool = True,
        storage_root: Path | None = None,
        exclude_patterns: List[str] | None = None,
    ) -> None:
        config = FileSystemConfig(
            path=path,
            include_patterns=include_patterns or ["*"],
            fail_fast=fail_fast,
            exclude_patterns=exclude_patterns or [],
            change_tracking=change_tracking,  # type: ignore[arg-type]
            ocr_enabled=ocr_enabled,
            table_structure=table_structure,
            code_chunking=code_chunking,
            max_chunk_tokens=max_chunk_tokens,
            excluded_dirs=excluded_dirs or [],
            respect_gitignore=respect_gitignore,
        )

        self._path = config.path
        self._include_patterns = config.include_patterns
        self._fail_fast = config.fail_fast
        self._config = config

        roots = set(default_storage_roots(self._path))
        if storage_root is not None:
            root = storage_root.expanduser().resolve()
            roots.add(
                root / "data"
                if root == Path(self._path).expanduser().resolve()
                else root
            )

        self._reader = FilesDocumentReader(
            base_path=self._path,
            include_patterns=self._include_patterns,
            fail_fast=self._fail_fast,
            ocr=config.ocr_enabled,
            table_structure=config.table_structure,
            max_tokens=config.max_chunk_tokens,
            excluded_dirs=config.excluded_dirs or None,
            respect_gitignore=config.respect_gitignore,
            change_tracking=config.change_tracking,
            code_chunking=config.code_chunking,
            excluded_paths=roots,
            exclude_patterns=config.exclude_patterns,
        )
        self._converter = FilesDocumentConverter()
        self._change_tracker = ChangeTracker(
            base_path=self._path,
            strategy=config.change_tracking,
        )

    # -- BaseConnector protocol -------------------------------------------

    @property
    def reader(self) -> FilesDocumentReader:
        return self._reader

    @property
    def converter(self) -> FilesDocumentConverter:
        return self._converter

    @property
    def connector_type(self) -> str:
        return "localFiles"

    def __repr__(self) -> str:
        return (
            f"FileSystemConnector(path='{self._path}', "
            f"include_patterns={self._include_patterns})"
        )

    # -- change tracking --------------------------------------------------

    def get_changes(self, state: IndexState | None = None) -> list[FileChange]:
        """Detect changes since *state* (or treat everything as new)."""
        file_paths = list(self._reader._iter_file_paths())
        return self._change_tracker.detect_changes(file_paths, state or IndexState())

    def get_files_to_process(self, state: IndexState | None = None) -> list[Path]:
        """Return paths of added/modified files (filtered through patterns)."""
        changes = self.get_changes(state)
        return [
            Path(self._path) / ch.path
            for ch in changes
            if ch.status in ("added", "modified")
        ]

    def get_deletions(self, state: IndexState | None = None) -> list[str]:
        """Return relative paths of deleted files (= document IDs)."""
        changes = self.get_changes(state)
        return [ch.path for ch in changes if ch.status == "deleted"]

    def build_state(self) -> IndexState:
        """Build a fresh state snapshot from current files."""
        file_paths = list(self._reader._iter_file_paths())
        return self._change_tracker.build_state(file_paths)

    def save_state(self, storage_path: str) -> None:
        state = self.build_state()
        state_file = Path(storage_path) / "state.json"
        state_file.parent.mkdir(parents=True, exist_ok=True)
        # Atomic: a reader never sees half a baseline.
        partial = state_file.with_name(f"{state_file.name}.tmp-{os.getpid()}")
        try:
            partial.write_text(state.to_json())
            os.replace(partial, state_file)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise

    def load_state(self, storage_path: str) -> IndexState | None:
        state_file = Path(storage_path) / "state.json"
        if state_file.exists():
            return IndexState.from_json(state_file.read_text())
        return None

    # -- config integration -----------------------------------------------

    @classmethod
    def config_spec(cls) -> dict:
        return {
            "path": {
                "type": "str",
                "required": True,
                "secret": False,
                "description": "Root directory path to scan for files",
            },
            "include_patterns": {
                "type": "list",
                "required": False,
                "secret": False,
                "default": ["*"],
                "description": "Patterns for files to include; prefix with '!' to exclude (e.g. ['*', '!*.pyc'])",
            },
            "fail_fast": {
                "type": "bool",
                "required": False,
                "secret": False,
                "default": False,
                "description": "Stop indexing on first error (True) or continue (False)",
            },
            "exclude_patterns": {
                "type": "list",
                "required": False,
                "secret": False,
                "default": [],
                "description": (
                    "Patterns (regex or glob) for files or directories to exclude; "
                    "a directory with a trailing '/' drops its whole subtree"
                ),
            },
            "change_tracking": {
                "type": "str",
                "required": False,
                "secret": False,
                "default": "auto",
                "description": "Change detection strategy (auto/git/content_hash/mtime/none)",
            },
            "ocr_enabled": {
                "type": "bool",
                "required": False,
                "secret": False,
                "default": True,
                "description": "Enable OCR for scanned documents",
            },
            "table_structure": {
                "type": "bool",
                "required": False,
                "secret": False,
                "default": True,
                "description": "Enable table structure recognition",
            },
            "max_chunk_tokens": {
                "type": "int",
                "required": False,
                "secret": False,
                "default": 512,
                "description": "Maximum tokens per chunk",
            },
        }

    @classmethod
    def from_config(cls, config_service: ConfigService) -> "FileSystemConnector":
        config_service.register(FileSystemConfig, path="sources.files")
        provider = config_service.bind()
        cfg = provider.get(FileSystemConfig)

        return cls(
            path=cfg.path,
            include_patterns=cfg.include_patterns,
            fail_fast=cfg.fail_fast,
            change_tracking=cfg.change_tracking,
            ocr_enabled=cfg.ocr_enabled,
            table_structure=cfg.table_structure,
            code_chunking=cfg.code_chunking,
            max_chunk_tokens=cfg.max_chunk_tokens,
            excluded_dirs=cfg.excluded_dirs,
            respect_gitignore=cfg.respect_gitignore,
            storage_root=config_service.resolver.resolve_root(
                config_service.resolve_storage_mode()
            ),
            exclude_patterns=cfg.exclude_patterns,
        )

    @classmethod
    def from_manifest(
        cls, manifest: Manifest, config_service: object, *, storage_path: str
    ) -> ConnectorRun:
        """Rebuild the files reader/converter for an incremental update.

        Loads the change-tracker state from ``storage_path`` and scopes the
        reader to changed files, returning the deletions to prune and a
        ``post_run`` hook that persists the new state. Every key in the stored
        ``reader`` block is restored onto the rebuilt connector (change
        strategy, ocr/table/code-chunking/token budget, exclusions) so an
        update honours the settings the collection was created with instead of
        silently reverting to ``FileSystemConfig`` defaults. ``config_service``
        supplies the active storage root for traversal exclusions.
        """
        rd = manifest.reader.model_dump(by_alias=True)
        base_path = rd.get("basePath")
        if not base_path:
            raise ConfigurationError(
                f"Files manifest for collection '{manifest.collection_name}' is "
                "missing 'basePath'; cannot rebuild connector for incremental update"
            )
        connector = cls(
            path=base_path,
            include_patterns=rd.get("includePatterns") or ["*"],
            fail_fast=rd.get("failFast", False),
            change_tracking=rd.get("changeTracking", "auto"),
            ocr_enabled=rd.get("ocr", True),
            table_structure=rd.get("tableStructure", True),
            code_chunking=rd.get("codeChunking", True),
            max_chunk_tokens=rd.get("maxChunkTokens", 512),
            excluded_dirs=rd.get("excludedDirs") or None,
            respect_gitignore=rd.get("respectGitignore", True),
            storage_root=(
                config_service.resolver.resolve_root(
                    config_service.resolve_storage_mode()
                )
                if isinstance(config_service, ConfigService)
                else None
            ),
            exclude_patterns=rd.get("excludePatterns") or [],
        )

        state = connector.load_state(storage_path)
        specific_files: List[str] | None = None
        deletions: List[str] = []
        if state is not None and state.chunker_version != CHUNKER_VERSION:
            # The collection's chunks were produced by a different parse+chunk
            # generation. Change tracking cannot see that — the files are
            # untouched — so it would scope the run to nothing and replay the
            # old chunks forever. Read every document once; post_run stamps the
            # current generation, so the NEXT update is incremental again.
            # Deletions still come from the old state: a file removed while the
            # collection was stale must be pruned either way.
            logger.info(
                "Chunker generation changed for '{}' ({} -> {}); re-reading "
                "every document once.",
                manifest.collection_name,
                state.chunker_version,
                CHUNKER_VERSION,
            )
            deletions = connector.get_deletions(state)
        elif state is not None:
            specific_files = [str(p) for p in connector.get_files_to_process(state)]
            deletions = connector.get_deletions(state)

        cfg = connector._config
        reader = FilesDocumentReader(
            base_path=connector._path,
            include_patterns=connector._include_patterns,
            fail_fast=connector._fail_fast,
            ocr=cfg.ocr_enabled,
            table_structure=cfg.table_structure,
            max_tokens=cfg.max_chunk_tokens,
            excluded_dirs=cfg.excluded_dirs or None,
            specific_files=specific_files,
            excluded_paths=connector.reader._excluded_paths,
            respect_gitignore=cfg.respect_gitignore,
            change_tracking=cfg.change_tracking,
            code_chunking=cfg.code_chunking,
            exclude_patterns=cfg.exclude_patterns,
        )

        def _save_state() -> None:
            connector.save_state(storage_path)

        return ConnectorRun(reader, connector.converter, deletions, _save_state)


__all__ = ["FileSystemConnector"]
