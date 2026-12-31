"""Resolve script imports against the recorded inventory without executing them."""

from pathlib import Path
from typing import TYPE_CHECKING

from indexed.protocols.links import NodeKey

from .import_paths import relative_target

if TYPE_CHECKING:
    from .file_resolution import FileInventory

_PACKAGES = {
    ".rb": "ruby",
    ".php": "php",
    ".r": "r",
    ".lua": "lua",
    ".ps1": "powershell",
    ".pl": "perl",
    ".pm": "perl",
    ".jl": "julia",
}


def _path_import(suffix: str, name: str) -> bool:
    return (
        name.startswith(("./", "../"))
        or suffix in {".sh", ".bash", ".zsh"}
        or (
            suffix == ".ps1"
            and ("/" in name or name.lower().endswith((".ps1", ".psm1", ".psd1")))
        )
    )


def _paths(path: Path, name: str) -> set[str]:
    suffix = path.suffix.lower()
    if _path_import(suffix, name):
        target = relative_target(path.parent, name)
        if target is None or not target.name:
            return set()
        local = target.as_posix()
        if suffix == ".rb" and not local.endswith(".rb"):
            return {local + ".rb"}
        return {local}
    if name.startswith((".", "/")) or ".." in name.split("/"):
        return set()
    if suffix == ".rb":
        file = name if name.endswith(".rb") else name + ".rb"
        return {file, "lib/" + file}
    if suffix == ".php":
        file = name.replace("\\", "/") + ".php"
        return {file, "src/" + file}
    if suffix == ".lua":
        file = name.replace(".", "/")
        return {file + ".lua", file + "/init.lua"}
    if suffix in {".pl", ".pm"}:
        file = name.replace("::", "/") + ".pm"
        return {file, "lib/" + file}
    if suffix == ".ps1":
        return {name + ".psm1", f"{name}/{name}.psm1"}
    if suffix == ".jl":
        return {"src/" + name.partition(".")[0] + ".jl"}
    return set()


def resolve(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    return {inventory.files[f] for f in _paths(path, name) if f in inventory.files}


def module(path: Path, name: str) -> NodeKey | None:
    suffix = path.suffix.lower()
    language = _PACKAGES.get(suffix)
    if (
        not language
        or not name
        or name.startswith((".", "/"))
        or ".." in name.split("/")
        or _path_import(suffix, name)
    ):
        return None
    return NodeKey("module", language, name)
