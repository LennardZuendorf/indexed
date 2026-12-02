"""Configuration schema for FileSystem connector."""

import fnmatch
import re
from pathlib import Path
from typing import List, Literal

from pydantic import BaseModel, Field, field_validator

# Directories always pruned during traversal (VCS metadata, build artefacts, env dirs).
#
# ``.indexed`` is indexed's own storage convention: ``./.indexed`` (local mode)
# and ``~/.indexed`` (global mode) both carry config, collections and caches —
# never source content. Pruning it by name keeps a collection from indexing its
# own index (issue #279 follow-up); a *legitimate* source directory literally
# named ``.indexed`` is therefore skipped unless the caller passes an explicit
# ``excluded_dirs`` list without it. The reader additionally prunes the resolved
# storage roots by absolute path, so this holds even when the name list is
# overridden.
DEFAULT_EXCLUDED_DIRS: List[str] = [
    ".indexed",
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".eggs",
]


class FileSystemConfig(BaseModel):
    """Type-safe configuration for FileSystem connector."""

    path: str = Field(..., description="Path to files or directory")
    include_patterns: List[str] = Field(
        default=["*"],
        description=(
            "Patterns for files to include (glob or regex). "
            "Prefix a pattern with '!' to exclude matching files, e.g. ['*', '!*.pyc', '!dist/*']."
        ),
    )
    fail_fast: bool = Field(
        default=False, description="Stop indexing on first error (yes/no)"
    )
    exclude_patterns: List[str] = Field(
        default_factory=list,
        description=(
            "Patterns (regex or glob) for files or directories to exclude. A pattern "
            "matches the base-relative path, or an ancestor directory with a trailing "
            "'/', so '\\.worktrees/' drops that whole subtree."
        ),
    )

    # New fields for upgraded connector
    change_tracking: Literal["auto", "git", "content_hash", "mtime", "none"] = Field(
        default="auto",
        description="Change detection strategy for incremental indexing",
    )
    ocr_enabled: bool = Field(
        default=True, description="Enable OCR for scanned documents"
    )
    table_structure: bool = Field(
        default=True, description="Enable table structure recognition"
    )
    code_chunking: bool = Field(
        default=True, description="Enable AST-aware code chunking"
    )
    max_chunk_tokens: int = Field(default=512, description="Maximum tokens per chunk")
    excluded_dirs: List[str] = Field(
        default_factory=lambda: list(DEFAULT_EXCLUDED_DIRS),
        description="Directory names to prune before descending (e.g. node_modules, .venv)",
    )
    respect_gitignore: bool = Field(
        default=True,
        description="Respect .gitignore files and skip default noise directories (node_modules, .venv, __pycache__, etc.)",
    )

    @field_validator("include_patterns", mode="before")
    @classmethod
    def normalize_patterns(cls, patterns: List[str]) -> List[str]:
        """Accept both regex and glob patterns; strip '!' prefix before compiling.

        Valid regex is kept as-is. Patterns that fail regex compilation are
        treated as globs: ``fnmatch.translate`` is called only to confirm the
        glob is parseable (an unparseable pattern still raises), but the
        original glob text is what's stored -- not the translated regex --
        so it survives into the manifest and any user-facing display.
        ``FilesDocumentReader._compile`` re-derives the working regex from
        this raw text at match time via the identical fallback.
        """
        result = []
        for pattern in patterns:
            prefix = "!" if pattern.startswith("!") else ""
            bare = pattern[1:] if prefix else pattern
            try:
                re.compile(bare)
            except re.error:
                fnmatch.translate(bare)
            result.append(prefix + bare)
        return result

    @field_validator("path")
    @classmethod
    def validate_path_exists(cls, v: str) -> str:
        """Validate that the provided filesystem path exists."""
        if not Path(v).exists():
            raise ValueError(f"Path does not exist: {v}")
        return v


# Alias for backward compatibility with registry
LocalFilesConfig = FileSystemConfig

__all__ = [
    "FileSystemConfig",
    "LocalFilesConfig",
    "DEFAULT_EXCLUDED_DIRS",
]
