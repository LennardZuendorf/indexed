"""Resolve relative JS and TS module names within a staged file inventory."""

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from indexed.core.v2.file_resolution import FileInventory
    from indexed.protocols.links import NodeKey

_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")


def resolve(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    """Prefer exact files over inferred extensions, then directory indexes."""
    if name not in {".", ".."} and not name.startswith(("./", "../")):
        return set()
    parts = list(path.parent.parts)
    for part in name.split("/"):
        if part == "..":
            if not parts:
                return set()
            parts.pop()
        elif part not in {"", "."}:
            parts.append(part)
    files = inventory.files

    def inferred(stem: str, extensions: tuple[str, ...]) -> set[NodeKey]:
        return {files[stem + ext] for ext in extensions if stem + ext in files}

    base = "/".join(parts)
    if base and name.split("/")[-1] not in {"", ".", ".."}:
        if base in files:
            return {files[base]}
        # A TypeScript source can refer to its emitted JavaScript filename.
        if base.endswith((".js", ".jsx")):
            return inferred(base.rsplit(".", 1)[0], (".ts", ".tsx"))
        if found := inferred(base, _EXTENSIONS):
            return found
    return inferred(f"{base}/index" if base else "index", _EXTENSIONS)
