"""Index Java source trees and Go package directories once per inventory."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from indexed.core.v2.file_resolution import FileInventory
    from indexed.protocols.links import NodeKey


def _java_name(path: str) -> str:
    for marker in ("/src/main/java/", "/src/test/java/"):
        if marker in "/" + path:
            path = ("/" + path).rsplit(marker, 1)[1]
            break
    else:
        path = path.removeprefix("src/")
    return path.removesuffix(".java").replace("/", ".")


def build_index(
    files: dict[str, NodeKey], roots: tuple[str, ...]
) -> dict[str, set[NodeKey]]:
    packages: dict[str, set[NodeKey]] = {}
    module = next((r[3:] for r in roots if r.startswith("go:")), "")
    for path, key in files.items():
        if path.endswith(".java"):
            packages.setdefault("java:" + _java_name(path), set()).add(key)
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
        return inventory.packages.get("java:" + name, set())
    if not name.startswith(("./", "../")):
        return inventory.packages.get("go:" + name, set())
    directory = list(path.parent.parts)
    for part in name.split("/"):
        if part == "..":
            if not directory:
                return set()
            directory.pop()
        elif part not in {"", "."}:
            directory.append(part)
    return inventory.packages.get("dir:" + "/".join(directory), set())
