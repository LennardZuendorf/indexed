"""Lexical import paths relative to a collection, independent of the host filesystem."""

from pathlib import Path


def relative_target(parent: Path, name: str) -> Path | None:
    """Join a literal to a relative folder, rejecting even temporary escapes."""
    if not name or name.startswith("/") or "\\" in name or ":" in name or "\0" in name:
        return None
    for part in Path(name).parts:
        if part == "..":
            if parent == parent.parent:
                return None
            parent = parent.parent
        else:
            parent /= part
    return parent
