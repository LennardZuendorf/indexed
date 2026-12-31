"""Resolve relative JS and TS module names within a staged file inventory."""

from pathlib import Path
from typing import TYPE_CHECKING

from .import_paths import relative_target

if TYPE_CHECKING:
    from indexed.core.v2.file_resolution import FileInventory
    from indexed.protocols.links import NodeKey

_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


def resolve(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    """Prefer exact files over inferred extensions, then directory indexes."""
    if name not in {".", ".."} and not name.startswith(("./", "../")):
        return set()
    target = relative_target(path.parent, name)
    if target is None:
        return set()
    files = inventory.files

    def inferred(stem: str, extensions: tuple[str, ...]) -> set[NodeKey]:
        return {files[stem + ext] for ext in extensions if stem + ext in files}

    base = "/".join(target.parts)
    if base and name.split("/")[-1] not in {"", ".", ".."}:
        if base in files:
            return {files[base]}
        # A TypeScript source can refer to its emitted JavaScript filename.
        if base.endswith((".mjs", ".cjs")):
            return inferred(base[:-2], ("ts",))
        if base.endswith((".js", ".jsx")):
            return inferred(base.rsplit(".", 1)[0], (".ts", ".tsx"))
        if found := inferred(base, _EXTENSIONS):
            return found
    return inferred(f"{base}/index" if base else "index", _EXTENSIONS)
