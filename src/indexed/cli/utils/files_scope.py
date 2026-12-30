"""One file as a Files source: the scope, its pin, and how to read it back.

``index create files --path docs/NOTES.md`` is advertised by ``--path``'s help
and used to fail with a bare path. ``FilesDocumentReader`` refuses a
non-directory base on purpose — a source that *became* a file must not read as
"every document deleted" — so the narrowing happens here, at the CLI boundary:
the folder becomes the path and an escaped exact match on the file's name
becomes the include pattern. Those two values are exactly what the create flow
overlays onto ``sources.files`` and what the manifest's ``reader`` block
replays, so ``index update`` keeps the one-file scope instead of widening to
the folder.
"""

from __future__ import annotations

import fnmatch
import os
import re

from indexed.config.errors import ConfigurationError


def _compile(pattern: str) -> re.Pattern[str]:
    """Compile as regex, falling back to glob — the reader's own rule."""
    try:
        return re.compile(pattern)
    except re.error:
        return re.compile(fnmatch.translate(pattern))


def scope_files_overrides(overrides: dict) -> dict:
    """Rewrite a single-file ``path`` into folder + exact include pattern.

    Anything that is not an existing file (a folder, a missing path, no path)
    is returned untouched, so every existing error keeps its own wording.
    ``include_patterns`` beside a single file is refused: two ways to narrow one
    scope is a contradiction, and a union would quietly widen past the file.
    """
    path = overrides.get("path")
    if not isinstance(path, str) or not path or not os.path.isfile(path):
        return overrides

    given = [p for p in overrides.get("include_patterns") or [] if p != "*"]
    if given:
        raise ConfigurationError(
            f"'{path}' is a single file; include patterns cannot narrow it "
            "further — point the path at its folder to use them"
        )
    return {
        **overrides,
        "path": os.path.dirname(path) or os.curdir,
        "include_patterns": [re.escape(os.path.basename(path))],
    }


def single_file_scope(base_path: str, include_patterns: list[str]) -> str | None:
    """The one file a Files collection is narrowed to, or ``None``.

    Reads a collection's scope back the way the reader applies it — one positive
    pattern that fullmatches exactly one file directly under ``base_path`` and no
    negation. That is what a single-file ``--path`` produces, so a summary can
    name the file instead of only the folder it was narrowed from.
    """
    positive = [p for p in include_patterns or [] if not p.startswith("!")]
    negated = [p for p in include_patterns or [] if p.startswith("!")]
    if len(positive) != 1 or negated:
        return None
    pattern = _compile(positive[0])
    try:
        names = os.listdir(base_path)
    except OSError:
        return None
    matched = [
        name
        for name in names
        if os.path.isfile(os.path.join(base_path, name)) and pattern.fullmatch(name)
    ]
    if len(matched) != 1:
        return None
    return os.path.join(base_path, matched[0])
