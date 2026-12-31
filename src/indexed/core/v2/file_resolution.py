"""Resolve recorded declarations against the staged inventory, never executing imports."""

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from . import native_imports, package_imports, web_imports
from indexed.protocols.import_languages import (
    GRAMMAR_ALIASES,
    TEXT_IMPORTS,
    SCRIPT,
    TYPED,
    EXTRA,
)
from indexed.protocols.links import (
    FileDeclaration,
    NodeKey,
    Proof,
    Reference,
    parse_node_id,
)

FILE_RELATIONS = {"imports", "links", "references"}


@dataclass(frozen=True)
class FileResolution:
    status: Literal["resolved", "unresolved", "ambiguous", "rejected"]
    reference: Reference | None = None
    deferred: str | None = None


@dataclass
class FileInventory:
    root: Path
    files: dict[str, NodeKey]
    roots: tuple[str, ...] = ()
    checkout: Path | None = None
    modules: dict[str, set[NodeKey]] = field(init=False, default_factory=dict)
    rust_paths: dict[Path, set[NodeKey]] = field(init=False, default_factory=dict)
    packages: dict[str, set[NodeKey]] = field(init=False, default_factory=dict)
    paths: dict[NodeKey, tuple[Path, Path]] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        self.packages = package_imports.build_index(self.files, self.roots)
        # A package chain establishes its own dotted name, never a basename alias.
        packages = {Path(p).parent for p in self.files if Path(p).name == "__init__.py"}
        for path, key in self.files.items():
            file = Path(path)
            if file.suffix != ".py":
                continue
            module = file.parent if file.name == "__init__.py" else file.with_suffix("")
            roots = {
                Path("."),
                *(Path(r) for r in self.roots if not r.startswith("go:")),
            }
            if file.parent in packages:
                parent = file.parent
                while parent in packages and parent != parent.parent:
                    parent = parent.parent
                roots.add(parent)
            for root in roots:
                try:
                    parts = module.relative_to(root).parts
                except ValueError:
                    continue
                if not parts or not all(part.isidentifier() for part in parts):
                    continue
                name = ".".join(parts)
                self.modules.setdefault(name, set()).add(key)


def _text_resolver(suffix: str):
    if suffix in SCRIPT:
        from . import script_imports

        return script_imports
    if suffix in TYPED:
        from . import typed_imports

        return typed_imports
    if suffix in EXTRA:
        from . import extra_imports

        return extra_imports
    from . import common_imports

    return common_imports


def _imports(path: Path, name: str, inventory: FileInventory) -> set[NodeKey]:
    suffix = path.suffix.lower()
    if suffix in TEXT_IMPORTS:
        return _text_resolver(suffix).resolve(path, name, inventory)
    suffix = GRAMMAR_ALIASES.get(suffix, suffix)
    if suffix in {".ts", ".tsx", ".js", ".jsx"}:
        return web_imports.resolve(path, name, inventory)
    if suffix in {".java", ".go"}:
        return package_imports.resolve(path, name, inventory)
    if suffix in {".c", ".cpp", ".h", ".rs"}:
        return native_imports.resolve(path, name, inventory)
    module = name.lstrip(".")
    depth = len(name) - len(module)
    if not depth:
        return inventory.modules.get(module, set())
    if depth > len(path.parts) or (
        depth == len(path.parts) and "__init__.py" not in inventory.files
    ):
        return set()
    base = path.parents[depth - 1].joinpath(*module.split("."))
    candidates = [base / "__init__.py"]
    if module:
        candidates.append(base.with_suffix(".py"))
    return {
        inventory.files[p.as_posix()]
        for p in candidates
        if p.as_posix() in inventory.files
    }


def _destination(
    path: Path, fact: FileDeclaration, inventory: FileInventory
) -> Path | None:
    raw = fact.target.partition("#")[0].partition("?")[0]
    target = unquote(raw, errors="strict")
    if (
        not target
        or target.startswith("//")
        or "\\" in target
        or any(ord(c) < 32 for c in target)
        or urlsplit(target).scheme
    ):
        return None
    root = inventory.root
    base = path.parent
    if target.startswith("/") or (
        fact.relation == "references" and not target.startswith(("./", "../"))
    ):
        base = root
    boundary = inventory.checkout or root
    for part in Path(target.lstrip("/")).parts:
        if part == "..":
            if base == boundary:
                return None
            base = base.parent
        else:
            base /= part
            if base.is_symlink():
                return None
    return base if base.is_relative_to(boundary) else None


def resolve_local(
    source: NodeKey, fact: FileDeclaration, inventory: FileInventory
) -> FileResolution:
    """Only explicit file paths can be deferred to another verified collection."""
    paths = inventory.paths.get(source)
    if paths is None:
        path = Path(source.id)
        if not path.is_relative_to(inventory.root) or ".." in path.parts:
            return FileResolution("rejected")
        paths = path, path.relative_to(inventory.root)
        inventory.paths[source] = paths
    path, relative = paths
    if fact.relation == "imports":
        if relative.suffix.lower() == ".py" and not all(
            p.isidentifier() for p in fact.target.lstrip(".").split(".") if p
        ):
            return FileResolution("rejected")
        matches = _imports(relative, fact.target, inventory)
        if len(matches) != 1:
            return FileResolution("ambiguous" if matches else "unresolved")
        target = next(iter(matches))
    else:
        try:
            dest = _destination(path, fact, inventory)
        except ValueError, OSError:
            return FileResolution("rejected")
        if dest is None:
            return FileResolution("rejected")
        try:
            target = inventory.files.get(dest.relative_to(inventory.root).as_posix())
        except ValueError:
            target = None  # Sibling of a managed collection.
        if target is None:
            checkout = inventory.checkout
            return FileResolution(
                "unresolved",
                deferred=dest.relative_to(checkout).as_posix() if checkout else None,
            )
    return FileResolution(
        "resolved", Reference(source, fact.relation, target, fact.proof)
    )


def _checkout_root(directory: Path, root: Path) -> Path | None:
    from indexed.config.checkout_generations import (
        generation_directory,
        locate_checkout,
    )

    if directory.parent.parent.name != ".checkout-index":
        return None
    logical = directory.parent.parent.parent
    if generation_directory(logical, directory.parent.name) != directory:
        return None
    context = locate_checkout(root, logical)
    if context and context.root / context.source_path == root:
        return context.root
    return None


def declared_roots(root: Path) -> tuple[str, ...]:
    """Read literal source declarations without invoking project tooling."""
    roots = _python_roots(root)
    mod = root / "go.mod"
    try:
        if mod.is_symlink() or not mod.is_file():
            return roots
        with mod.open("rb") as stream:
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            return roots
        match = re.search(
            r'(?m)^[ \t]*module[ \t]+("?)'
            r"([a-zA-Z0-9._~+/-]+)\1[ \t]*(?://[^\n]*)?\r?$",
            data.decode(),
        )
        if match and not {"", ".", ".."}.intersection(match[2].split("/")):
            return (*roots, "go:" + match[2])
    except OSError, UnicodeError:
        pass
    return roots


def _python_roots(root: Path) -> tuple[str, ...]:
    import tomllib

    project = root / "pyproject.toml"
    try:
        if project.is_symlink() or not project.is_file():
            return ()
        with project.open("rb") as stream:
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            return ()
        config = tomllib.loads(data.decode("utf-8"))
        path = config["tool"]["setuptools"]["package-dir"][""]
        if not _relative(path) or not Path(path).parts:
            return ()
        if (root / path).resolve() != root / path:
            return ()
        return (Path(path).as_posix(),)
    except OSError, KeyError, TypeError, ValueError, RecursionError:
        return ()


def resolve_files(
    nodes: dict[str, dict[str, Any]], directory: Path, reader: dict[str, Any]
) -> tuple[list[tuple[str, str, str, dict]], tuple[str, ...]]:
    """Rebuild all derived facts, including those owned by unchanged files."""
    owners = {i: p for i, p in nodes.items() if i.startswith("file|local|")}
    if not owners:
        return [], ()
    base = reader.get("basePath")
    if not base:
        # Direct graph writers supply the converter's relative document id.
        first, row = next(iter(owners.items()))
        base = Path(parse_node_id(first).id)
        for _ in Path(row["doc"]).parts:
            base = base.parent
    root = Path(base).resolve()
    checkout = _checkout_root(directory, root)
    files = {}
    owner_ids = {}
    paths = {}
    for owner, row in owners.items():
        key = parse_node_id(owner)
        path = Path(key.id)
        for k in ("path", "pending", "checkout_path"):
            row.pop(k, None)
        if ".." in path.parts:
            continue
        try:
            relative = path.relative_to(root)
            if path.resolve(strict=False) != path:
                continue
        except ValueError, OSError:
            continue
        row["path"] = relative.as_posix()
        owner_ids[key] = owner
        paths[key] = path, relative
        if checkout:
            row["checkout_path"] = path.relative_to(checkout).as_posix()
        files[row["path"]] = key
    inventory = FileInventory(root, files, declared_roots(root), checkout)
    inventory.paths = paths
    native_imports.bind_overrides(inventory, owners)
    refs = []
    for key in files.values():
        source = owner_ids[key]
        row = owners[source]
        for index, declaration in enumerate(row.get("declarations", [])):
            fact = FileDeclaration(
                declaration["relation"],
                declaration["target"],
                Proof(**declaration["proof"]),
            )
            result = resolve_local(key, fact, inventory)
            if result.reference:
                refs.append(
                    (
                        source,
                        fact.relation,
                        owner_ids[result.reference.target],
                        declaration["proof"],
                    )
                )
            elif result.status != "rejected":
                if fact.relation == "imports" and (
                    result.status == "unresolved" or key.id.endswith(".go")
                ):
                    module = _module(key.id, fact.target)
                    if module:
                        refs.append(
                            (
                                source,
                                fact.relation,
                                module.node_id,
                                declaration["proof"],
                            )
                        )
                row.setdefault("pending", []).append(
                    {
                        "index": index,
                        "status": result.status,
                        "key": result.deferred,
                    }
                )
    return refs, inventory.roots


def _relative(value: str) -> bool:
    return (
        isinstance(value, str)
        and not Path(value).is_absolute()
        and ".." not in Path(value).parts
    )


def check_file_facts(row: dict[str, Any]) -> None:
    """Fail closed on damaged evidence before either updates or walks consume it."""
    for name in ("path", "checkout_path"):
        if name in row and not _relative(row[name]):
            raise ValueError("invalid indexed path")
    declarations = row.get("declarations", [])
    if not isinstance(declarations, list) or not isinstance(
        row.get("pending", []), list
    ):
        raise ValueError("invalid file facts")
    for fact in declarations:
        proof = Proof(**fact["proof"])
        if (
            fact["relation"] not in FILE_RELATIONS
            or not isinstance(fact["target"], str)
            or proof.kind != "text"
            or not isinstance(proof.truncated, bool)
            or not all(
                isinstance(s, str) for s in (proof.quote, proof.field, proof.locator)
            )
        ):
            raise ValueError("invalid declaration")
    for pending in row.get("pending", []):
        if (
            pending["status"] not in ("unresolved", "ambiguous")
            or not isinstance(pending["index"], int)
            or not 0 <= pending["index"] < len(declarations)
            or pending["key"] is not None
            and (
                not _relative(pending["key"])
                or declarations[pending["index"]]["relation"] == "imports"
            )
        ):
            raise ValueError("invalid pending declaration")


def _module(path: str, name: str) -> NodeKey | None:
    """An import spelling, never a claim about a package installation or version."""
    suffix = Path(path).suffix.lower()
    if suffix in TEXT_IMPORTS:
        return _text_resolver(suffix).module(Path(path), name)
    if (
        not name
        or name.startswith((".", "/", "#", "\\"))
        or any(c.isspace() for c in name)
    ):
        return None
    match GRAMMAR_ALIASES.get(suffix, suffix):
        case ".py":
            namespace = "python"
        case ".js" | ".jsx" | ".ts" | ".tsx":
            if ":" in name and not name.startswith("node:"):
                return None
            namespace = "js"
        case ".java":
            namespace = "java"
        case ".go":
            namespace = "go"
        case ".c" | ".h" | ".cpp":
            if not name.startswith("<") or not name.endswith(">"):
                return None
            namespace, name = "include", name[1:-1]
        case ".rs":
            name = name.removeprefix("::")
            if name.partition("::")[0] in {"self", "super", "crate"}:
                return None
            namespace = "rust"
        case _:
            return None
    return NodeKey("module", namespace, name) if name else None
