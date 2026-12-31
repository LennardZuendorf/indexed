"""Index JVM source trees and Go package directories once per inventory."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .import_paths import relative_target

if TYPE_CHECKING:
    from indexed.core.v2.file_resolution import FileInventory
    from indexed.protocols.links import NodeKey


_JVM = {".java": "java", ".kt": "kotlin", ".scala": "scala", ".groovy": "groovy"}


def _qualified_name(path: str) -> str:
    stem, _, ext = path.rpartition(".")
    for source in ("main", "test"):
        marker = f"/src/{source}/{_JVM['.' + ext]}/"
        if marker in "/" + stem:
            stem = ("/" + stem).rsplit(marker, 1)[1]
            break
    else:
        stem = stem.removeprefix("src/")
    return stem.replace("/", ".")


def build_index(
    files: dict[str, NodeKey], roots: tuple[str, ...]
) -> dict[str, set[NodeKey]]:
    packages: dict[str, set[NodeKey]] = {}
    module = next((r[3:] for r in roots if r.startswith("go:")), "")
    for path, key in files.items():
        if path.endswith(tuple(_JVM)):
            packages.setdefault("jvm:" + _qualified_name(path), set()).add(key)
        elif path.endswith(".go") and not path.endswith("_test.go"):
            directory = path.rpartition("/")[0]
            packages.setdefault("dir:" + directory, set()).add(key)
            if not module:
                continue
            name = "/".join(part for part in (module, directory) if part)
            packages.setdefault("go:" + name, set()).add(key)
    return packages


def resolve(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    if path.suffix.lower() == ".java":
        return inventory.packages.get("jvm:" + name, set())
    if not name.startswith(("./", "../")):
        return inventory.packages.get("go:" + name, set())
    folder = relative_target(path.parent, name)
    return (
        inventory.packages.get("dir:" + "/".join(folder.parts), set())
        if folder
        else set()
    )
