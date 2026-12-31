"""Resolve native dependencies against indexed paths without invoking a compiler."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from indexed.protocols.links import NodeKey

    from .file_resolution import FileInventory


def _literal(base: Path, name: str, inventory: FileInventory) -> NodeKey | None:
    if not name or name.startswith("/") or "\\" in name or ":" in name:
        return None
    for part in Path(name).parts:
        if part == "..":
            if base == base.parent:
                return None
            base = base.parent
        else:
            base /= part
    return inventory.files.get(base.as_posix())


def _header(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    if name.startswith('"') and name.endswith('"'):
        if local := _literal(path.parent, name[1:-1], inventory):
            return {local}
    elif not (name.startswith("<") and name.endswith(">")):
        return set()
    target = name[1:-1]
    if ".." in Path(target).parts:
        return set()
    return {
        key
        for parent in (Path("."), Path("include"))
        if (key := _literal(parent, target, inventory))
    }


def _crate_root(path: Path, inventory: FileInventory) -> Path:
    for parent in path.parents:
        if parent.name == "src" or any(
            (parent / main).as_posix() in inventory.files
            for main in ("lib.rs", "main.rs")
        ):
            return parent
    return Path(".")


def _module_dir(path: Path) -> Path:
    return (
        path.parent
        if path.name in {"main.rs", "lib.rs", "mod.rs"}
        else path.with_suffix("")
    )


def bind_overrides(inventory: FileInventory, owners: dict[str, dict[str, Any]]) -> None:
    """Bind #[path] before resolving uses, even for an absent override target."""
    for key, (_, path) in inventory.paths.items():
        if path.suffix.lower() != ".rs":
            continue
        for fact in owners[key.node_id].get("declarations", ()):
            name = fact["target"]
            if fact["relation"] != "imports" or not name.startswith("mod "):
                continue
            module, _, literal = name[4:].partition(" ")
            if literal:
                slot = _module_dir(path) / module.removeprefix("r#")
                targets = inventory.rust_paths.setdefault(slot, set())
                if target := _literal(path.parent, literal[1:-1], inventory):
                    targets.add(target)


def resolve(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    if path.suffix.lower() != ".rs":
        return _header(path, name, inventory)
    if name.startswith("mod ") and ' "' in name and name.endswith('"'):
        key = _literal(path.parent, name.partition(' "')[2][:-1], inventory)
        return {key} if key else set()
    declaration = name.startswith("mod ")
    parts = [s.removeprefix("r#") for s in name.removeprefix("mod ").split("::")]
    if not all(s.isidentifier() for s in parts):
        return set()
    root = _crate_root(path, inventory)
    base = root
    if declaration or parts[0] in {"self", "super"}:
        base = _module_dir(path)
        while parts and parts[0] == "super":
            if base == root:
                return set()
            base = base.parent
            parts.pop(0)
    if parts and parts[0] in {"crate", "self"}:
        parts.pop(0)
    if parts and (slot := base / parts[0]) in inventory.rust_paths:
        return inventory.rust_paths[slot]
    # A use may end with a type or associated item. Prefer its deepest module.
    while parts:
        module = base.joinpath(*parts)
        if module in inventory.rust_paths:
            return inventory.rust_paths[module]
        matches = {
            inventory.files[p.as_posix()]
            for p in (module.with_suffix(".rs"), module / "mod.rs")
            if p.as_posix() in inventory.files
        }
        if declaration or matches:
            return matches
        parts.pop()
    return set()
