"""Resolve static directives against conventional paths inside the inventory."""

from pathlib import Path
import re
from typing import TYPE_CHECKING

from indexed.protocols.links import NodeKey
from . import web_imports

from .import_paths import relative_target

if TYPE_CHECKING:
    from .file_resolution import FileInventory

_COMPONENTS = {".vue", ".svelte", ".astro"}


def _elixir(name: str) -> Path:
    def snake(part: str) -> str:
        value = re.sub("([A-Z]+)([A-Z][a-z])", r"\1_\2", part)
        return re.sub("([a-z0-9])([A-Z])", r"\1_\2", value).lower()

    return Path(*(snake(part) for part in name.split("."))).with_suffix(".ex")


def resolve(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    suffix = path.suffix.lower()
    if suffix in _COMPONENTS:
        return web_imports.resolve(path, name, inventory)

    def matches(*candidates: Path) -> set[NodeKey]:
        return {key for p in candidates if (key := inventory.files.get(p.as_posix()))}

    base = relative_target(path.parent, name)
    if base is None or not base.name:
        return set()
    if suffix == ".hs":
        target = Path(*name.split(".")).with_suffix(".hs")
        return matches(target, "src" / target, "app" / target, "test" / target)
    if suffix in {".ex", ".exs"}:
        target = _elixir(name)
        return matches(target, "lib" / target)
    if suffix in {".erl", ".hrl"}:
        if re.fullmatch(r"[a-z][\w@]*", name):
            target = Path(name + ".erl")
            return matches(target, "src" / target, path.parent / target)
        return matches(base) or matches(Path("include") / name, Path(name))
    if suffix == ".proto":
        return matches(Path(name)) or matches(base)
    if suffix == ".zig" and not name.endswith(".zig"):
        return set()
    if suffix in {".scss", ".sass"}:

        def scss(target: Path) -> set[NodeKey]:
            partial = target.with_name("_" + target.name)
            if target.suffix in {".scss", ".sass", ".css"}:
                return matches(target, partial)
            return matches(
                *(
                    p.parent / (p.name + ext)
                    for p in (target, partial)
                    for ext in (".scss", ".sass", ".css")
                )
            )

        return scss(base) or scss(base / "index")
    if suffix == ".less" and not base.suffix:
        return matches(base.with_suffix(".less"))
    return matches(base)


def module(path: Path, name: str) -> NodeKey | None:
    if not name or name.startswith((".", "/", "#")) or any(c.isspace() for c in name):
        return None
    suffix = path.suffix.lower()
    if suffix in _COMPONENTS and (":" not in name or name.startswith("node:")):
        return NodeKey("module", "js", name)
    if suffix == ".zig" and "/" not in name and not name.endswith(".zig"):
        return NodeKey("module", "zig", name)
    if suffix == ".hs":
        return NodeKey("module", "haskell", name)
    if suffix in {".ex", ".exs"}:
        return NodeKey("module", "elixir", name)
    if suffix in {".erl", ".hrl"} and re.fullmatch(r"[a-z][\w@]*", name):
        return NodeKey("module", "erlang", name)
    if suffix in {".scss", ".sass"} and name.startswith("sass:"):
        return NodeKey("module", "sass", name)
    return None
