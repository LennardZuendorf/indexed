"""Resolve literal includes and resource paths inside the staged file inventory."""

from pathlib import Path
from typing import TYPE_CHECKING

from indexed.protocols.links import NodeKey
from . import native_imports

if TYPE_CHECKING:
    from .file_resolution import FileInventory


def resolve(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    suffix = path.suffix.lower()
    if suffix in {".m", ".mm"} and name.startswith(('"', "<")):
        return native_imports.resolve(path, name, inventory)
    if name.startswith("res://"):
        base, target = Path("."), name[6:]
    elif name.startswith(("run ", "include ")):
        base, target = path.parent, name.split(" ", 1)[1]
    elif suffix == ".sol":
        base = path.parent if name.startswith(("./", "../")) else Path(".")
        target = name
    else:
        return set()
    key = native_imports._literal(base, target, inventory)
    return {key} if key else set()


def module(path: Path, name: str) -> NodeKey | None:
    if name.startswith((".", "/", '"', "run ", "include ", "res://")):
        return None
    if path.suffix.lower() in {".m", ".mm"}:
        if name.startswith("<"):
            return NodeKey("module", "include", name[1:-1])
        if name.startswith("@"):
            return NodeKey("module", "objc", name[1:])
        return NodeKey("module", "matlab", name)
    return NodeKey(
        "module", "solidity" if path.suffix.lower() == ".sol" else "fortran", name
    )
