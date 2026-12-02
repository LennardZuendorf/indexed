"""File-system document reader.

Discovers files under a directory tree and parses them via ``indexed-parsing``.
The primary output is ``ParsedDocument``; a legacy ``read_all_documents()``
method is kept for backward compatibility with the v1 core contract.
"""

from __future__ import annotations

import datetime
import fnmatch
import os
import re
import stat
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from loguru import logger

if TYPE_CHECKING:
    from indexed.parsing import ParsingModule
    from indexed.parsing.schema import ParsedDocument

from .change_tracker import ChangeStrategy
from .schema import DEFAULT_EXCLUDED_DIRS
from .v1_adapter import V1FormatAdapter


def default_storage_roots(base_path: str) -> frozenset[Path]:
    """Absolute storage roots that are never source content.

    Both storage modes live in a directory named ``.indexed``: the local root
    under the scanned tree (``<base>/.indexed``) and the global root
    (``~/.indexed``, which may itself sit inside a scanned tree). The files
    connector must not index them — that is how a collection ended up indexing
    its own ``.indexed/.gitignore`` (issue #279 follow-up).

    ``base_path`` is expected to be absolute (``normalize_base_path`` guarantees
    it); the global root is returned as-is so callers compare resolved paths.
    """
    from indexed.config.storage import get_global_root

    return frozenset({Path(base_path) / ".indexed", get_global_root()})


def normalize_base_path(raw_path: str) -> str:
    """Validate and normalize a files-source path.

    Shared by the CLI create prompt (foundation/6b bug E5) and this reader's
    ``basePath`` storage (bug E7):

    - Rejects empty/whitespace-only input. ``Path("")`` is equal to
      ``Path(".")`` and would otherwise pass existence checks and silently
      resolve to the current working directory.
    - Expands ``~`` and resolves to an absolute path so the stored value is
      stable regardless of the caller's CWD (an ``update`` run from a
      different directory still reads the originally intended directory).

    Raises:
        ValueError: if ``raw_path`` is empty or whitespace-only.
    """
    if not raw_path or not raw_path.strip():
        raise ValueError("Path is required")
    return str(Path(raw_path).expanduser().resolve())


class FilesDocumentReader:
    """Read and parse files from a local directory."""

    def __init__(
        self,
        base_path: str,
        include_patterns: list[str] | None = None,
        fail_fast: bool = False,
        start_from_time: datetime.datetime | None = None,
        specific_files: list[str] | None = None,
        *,
        ocr: bool = True,
        table_structure: bool = True,
        max_tokens: int = 512,
        excluded_dirs: list[str] | None = None,
        respect_gitignore: bool = True,
        change_tracking: ChangeStrategy = "auto",
        code_chunking: bool = True,
        excluded_paths: Iterable[str | Path] | None = None,
        exclude_patterns: list[str] | None = None,
    ) -> None:
        # Stored expanded + absolute so a later `update` from a different
        # CWD still reads the originally intended directory (foundation/6b
        # bug E7); see get_reader_details()["basePath"].
        self.base_path = normalize_base_path(base_path)
        self.include_patterns = include_patterns or ["*"]
        self.fail_fast = fail_fast
        self.start_from_time = start_from_time
        self.specific_files = specific_files
        self._excluded_dirs = frozenset(
            excluded_dirs if excluded_dirs is not None else DEFAULT_EXCLUDED_DIRS
        )
        self._respect_gitignore = respect_gitignore
        # Not read-path concerns, but this reader is the single writer of the
        # manifest ``reader`` block (engine calls get_reader_details()), so the
        # connector-owned settings it persists must live here too — otherwise
        # ``from_manifest`` reads a key nobody ever wrote and silently defaults.
        self._change_tracking = change_tracking
        self._code_chunking = code_chunking
        self._excluded_paths = self._normalize_excluded_paths(excluded_paths)

        # Split include_patterns into positive and negative (! prefix) at init.
        # `exclude_patterns` (CLI `--exclude`) joins the negative list: both are
        # "skip this path" patterns and share one matcher.
        positive = [p for p in self.include_patterns if not p.startswith("!")]
        negative = [p[1:] for p in self.include_patterns if p.startswith("!")]
        self.exclude_patterns = list(exclude_patterns or [])
        self.compiled_include_patterns = [self._compile(p) for p in positive]
        self._compiled_exclude_patterns = [
            self._compile(p) for p in negative + self.exclude_patterns
        ]

        # Lazy-init parsing module on first use
        self._parsing: ParsingModule | None = None
        self._ocr = ocr
        self._table_structure = table_structure
        self._max_tokens = max_tokens

    @staticmethod
    def _compile(pattern: str) -> re.Pattern[str]:
        """Compile a pattern as regex, falling back to glob."""
        try:
            return re.compile(pattern)
        except re.error:
            return re.compile(fnmatch.translate(pattern))

    def _normalize_excluded_paths(
        self, excluded_paths: Iterable[str | Path] | None
    ) -> frozenset[Path]:
        """Resolve the absolute-path guard set for this scan.

        Defaults to indexed's own storage roots (``<base>/.indexed`` and
        ``~/.indexed``). Roots that *contain* the scan root are dropped: if a
        caller deliberately points a collection inside a storage root, that
        request wins over the guard.
        """
        candidates = (
            default_storage_roots(self.base_path)
            if excluded_paths is None
            else {Path(p) for p in excluded_paths}
        )
        base = Path(self.base_path)
        guarded: set[Path] = set()
        for candidate in candidates:
            resolved = Path(candidate).expanduser().resolve()
            if resolved == base or base.is_relative_to(resolved):
                continue
            guarded.add(resolved)
        return frozenset(guarded)

    def _is_excluded_path(self, path: Path) -> bool:
        """True when *path* is a guarded storage root or sits inside one."""
        for root in self._excluded_paths:
            if path == root or path.is_relative_to(root):
                return True
        return False

    def _is_relative_excluded(self, relative_path: str) -> bool:
        """True when a base-relative path is inside a pruned dir or root."""
        parts = Path(relative_path).parts[:-1]
        if any(part in self._excluded_dirs for part in parts):
            return True
        return self._is_excluded_path(Path(self.base_path) / relative_path)

    @property
    def parsing(self) -> ParsingModule:
        """Lazily create the parsing module."""
        if self._parsing is None:
            from indexed.parsing import ParsingModule as _ParsingModule

            self._parsing = _ParsingModule(
                ocr=self._ocr,
                table_structure=self._table_structure,
                max_tokens=self._max_tokens,
                code_chunking=self._code_chunking,
            )
        return self._parsing

    # -- primary API (new) -----------------------------------------------

    def read_all_parsed(self) -> Iterator[ParsedDocument]:
        """Yield a ``ParsedDocument`` for every matching file."""
        success_files: list[str] = []
        error_files: list[str] = []

        for file_path in self._iter_file_paths():
            try:
                doc = self.parsing.parse(Path(file_path))
                # Populate modified_time in metadata
                doc.metadata["modified_time"] = self._read_file_modification_time(
                    file_path
                ).isoformat()

                if doc.metadata.get("error"):
                    error_files.append(file_path)
                else:
                    success_files.append(file_path)

                yield doc
            except Exception as exc:
                error_files.append(file_path)
                if self.fail_fast:
                    raise RuntimeError(f"Error reading file {file_path}") from exc
                logger.error("Error reading file {}: {}", file_path, exc)

        logger.info("Parsed {} files successfully", len(success_files))
        if error_files:
            logger.warning(
                "Could not parse {} file(s):\n{}",
                len(error_files),
                "\n".join(f"  - {f}" for f in error_files),
            )

    # -- backward-compat v1 API ------------------------------------------

    def read_all_documents(self) -> Iterator[dict]:
        """Yield v1-format dicts — backward compatible with core v1.

        Each dict has keys: ``fileRelativePath``, ``fileFullPath``,
        ``modifiedTime``, ``content``.
        """
        for parsed in self.read_all_parsed():
            yield V1FormatAdapter.reader_output(parsed, self.base_path)

    # -- helpers ----------------------------------------------------------

    def get_number_of_documents(self) -> int:
        if self.specific_files is not None:
            return len(self.specific_files)
        return len(list(self._iter_file_paths()))

    def get_reader_details(self) -> dict:
        return {
            "type": "localFiles",
            "basePath": self.base_path,
            "includePatterns": self.include_patterns,
            "excludePatterns": list(self.exclude_patterns),
            "failFast": self.fail_fast,
            "respectGitignore": self._respect_gitignore,
            "excludedDirs": list(self._excluded_dirs),
            "ocr": self._ocr,
            "tableStructure": self._table_structure,
            "maxChunkTokens": self._max_tokens,
            "changeTracking": self._change_tracking,
            "codeChunking": self._code_chunking,
        }

    def _iter_file_paths(self) -> Iterator[str]:
        """Yield matching file paths.

        If ``specific_files`` is set, iterate only those paths, applying the
        negation patterns from ``include_patterns``. Otherwise walk the full
        directory tree, pruning excluded directories before descending.
        """
        if self.specific_files is not None:
            for full_path in self.specific_files:
                if not os.path.isfile(full_path):
                    continue
                relative_path = os.path.relpath(full_path, self.base_path)
                if self._is_relative_excluded(relative_path):
                    continue
                if not self._is_file_negated(relative_path):
                    yield full_path
            return

        initial = os.stat(self.base_path)
        if not stat.S_ISDIR(initial.st_mode):
            raise NotADirectoryError(self.base_path)

        def raise_walk_error(error: OSError) -> None:
            raise error

        # Accumulate (gitignore_dir, PathSpec) tuples as we descend.
        gitignore_specs: list[tuple[Path, Any]] = []

        for root, dirs, files in os.walk(
            self.base_path, topdown=True, onerror=raise_walk_error
        ):
            root_path = Path(root)

            # Load .gitignore present in the current directory before pruning.
            if self._respect_gitignore:
                gi_file = root_path / ".gitignore"
                if gi_file.is_file():
                    try:
                        import pathspec as _pathspec

                        lines = gi_file.read_text(
                            encoding="utf-8", errors="replace"
                        ).splitlines()
                        spec = _pathspec.PathSpec.from_lines("gitwildmatch", lines)
                        gitignore_specs.append((root_path, spec))
                    except Exception:
                        pass

            # Prune subdirectories in-place to avoid descending into noise dirs.
            dirs[:] = [
                d
                for d in dirs
                if not self._is_dir_pruned(root_path / d, gitignore_specs)
            ]

            for file_name in files:
                full_path = os.path.join(root, file_name)
                relative_path = os.path.relpath(full_path, self.base_path)

                if (
                    os.path.isfile(full_path)
                    and self._is_file_included(relative_path)
                    and not self._is_file_negated(relative_path)
                    and not self._is_file_gitignored(Path(full_path), gitignore_specs)
                    and (
                        self.start_from_time is None
                        # ``.timestamp()`` on both sides: the reader's value is
                        # UTC-aware, a caller's cutoff may be naive local. The
                        # instants are what this filter is about.
                        or self._read_file_modification_time(full_path).timestamp()
                        >= self.start_from_time.timestamp()
                    )
                ):
                    yield full_path

        final = os.stat(self.base_path)
        if (initial.st_dev, initial.st_ino) != (final.st_dev, final.st_ino):
            raise OSError(
                f"Source directory changed during enumeration: {self.base_path}"
            )

    def _is_file_included(self, file_path: str) -> bool:
        return any(
            pattern.fullmatch(file_path) for pattern in self.compiled_include_patterns
        )

    def _is_file_negated(self, file_path: str) -> bool:
        """True if the path matches a negation (!) or ``--exclude`` pattern.

        A pattern matches with ``re.fullmatch`` against the base-relative POSIX
        path *or* any ancestor directory with a trailing ``/`` — so naming a
        directory (``\\.worktrees/``) drops its whole subtree, not just a file
        pattern that spells out every descendant.
        """
        parts = Path(file_path).parts
        candidates = ["/".join(parts)]
        candidates.extend("/".join(parts[:i]) + "/" for i in range(1, len(parts)))
        return any(
            pattern.fullmatch(candidate)
            for pattern in self._compiled_exclude_patterns
            for candidate in candidates
        )

    def _is_dir_excluded_by_pattern(self, dir_path: Path) -> bool:
        """True if a directory itself matches an exclusion pattern."""
        try:
            relative = dir_path.relative_to(self.base_path)
        except ValueError:
            return False
        if not relative.parts:
            return False
        parts = relative.parts
        candidates = ["/".join(parts[:i]) + "/" for i in range(1, len(parts) + 1)]
        return any(
            pattern.fullmatch(candidate)
            for pattern in self._compiled_exclude_patterns
            for candidate in candidates
        )

    def _is_dir_pruned(
        self, dir_path: Path, gitignore_specs: list[tuple[Path, Any]]
    ) -> bool:
        """Return True if this directory should be excluded before descending."""
        if self._is_excluded_path(dir_path):
            return True
        if dir_path.name in self._excluded_dirs:
            return True
        if self._is_dir_excluded_by_pattern(dir_path):
            return True
        if not self._respect_gitignore:
            return False
        for spec_dir, spec in gitignore_specs:
            try:
                rel = dir_path.relative_to(spec_dir)
            except ValueError:
                continue
            rel_str = rel.as_posix()
            if spec.match_file(rel_str + "/") or spec.match_file(rel_str):
                return True
        return False

    def _is_file_gitignored(
        self, file_path: Path, gitignore_specs: list[tuple[Path, Any]]
    ) -> bool:
        """Return True if this file is matched by any loaded gitignore spec."""
        if not self._respect_gitignore:
            return False
        for spec_dir, spec in gitignore_specs:
            try:
                rel = file_path.relative_to(spec_dir)
            except ValueError:
                continue
            if spec.match_file(rel.as_posix()):
                return True
        return False

    @staticmethod
    def _read_file_modification_time(file_path: str) -> datetime.datetime:
        """The file's mtime as an **offset-aware UTC** datetime.

        Offset-aware on purpose: the value is persisted on the node (via
        ``isoformat()``) and re-read by a *different* process at query time, so
        it must be self-describing or a zone/DST change silently shifts it
        (#279 B1). A naive local value only round-trips inside one zone.
        """
        mod_time = os.path.getmtime(file_path)
        return datetime.datetime.fromtimestamp(mod_time, datetime.timezone.utc)
