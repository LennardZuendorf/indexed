"""Resolve script loads, Dart URIs and qualified JVM type names in the staged inventory."""

from pathlib import Path
from typing import TYPE_CHECKING

from indexed.protocols.links import NodeKey

from .import_paths import relative_target

if TYPE_CHECKING:
    from indexed.core.v2.file_resolution import FileInventory

_FAMILIES = {
    ".cs": "csharp",
    ".csx": "csharp",
    ".fs": "fsharp",
    ".fsx": "fsharp",
    ".vb": "vb",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".scala": "scala",
    ".sc": "scala",
    ".dart": "dart",
    ".groovy": "groovy",
}


def resolve(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    lang = _FAMILIES[path.suffix.lower()]
    if lang in {"kotlin", "scala", "groovy"}:
        return inventory.packages.get("jvm:" + name, set())
    if lang != "dart" and not name.startswith("#load "):
        return set()
    name = name.removeprefix("#load ").replace("\\", "/")
    target = relative_target(path.parent, name)
    key = inventory.files.get(target.as_posix()) if target else None
    return {key} if key else set()


def module(path: Path, name: str) -> NodeKey | None:
    lang = _FAMILIES[path.suffix.lower()]
    if not name or name.startswith(("#load ", ".", "/", "\\")):
        return None
    if lang == "dart" and not name.startswith(("dart:", "package:")):
        return None
    return NodeKey("module", lang, name)
