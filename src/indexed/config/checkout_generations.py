"""Per-ref, per-worktree immutable code indexes under one logical collection."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager, ExitStack
from dataclasses import replace
from datetime import datetime
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
from uuid import uuid4

from indexed.protocols.developer import CheckoutContext
from indexed.utils import git_meta
from indexed.utils.publish_lock import reading

from .errors import ConfigurationError
from .workspace_selection import find_definition, find_git_root, load_definition

_BUILD = Callable[[CheckoutContext, Path, Path | None], dict[str, Any]]
_STORE = ".checkout-index"
_INDEX = "bindings.json"


class CheckoutRepositoryError(ConfigurationError):
    """The collection belongs to another repository."""


def _git(root: Path, *args: str) -> str:
    result = git_meta._run(str(root), *args)
    if result is None:
        raise ConfigurationError(
            f"Git checkout unavailable at {root}: {args[0]} failed"
        )
    return result.removesuffix("\n")


def _hash(value: str) -> str:
    return sha256(os.fsencode(value)).hexdigest()


def _remote(root: Path) -> str:
    url = git_meta._run(str(root), "remote", "get-url", "origin")
    return _hash(url.strip()) if url else ""


def _identity(workspace: Path, name: str, relative: str) -> CheckoutContext:
    root = find_git_root(workspace)
    if not root or not root.is_dir():
        raise ConfigurationError(f"Git checkout unavailable at {workspace}")
    source = root / relative
    if (
        not source.is_relative_to(root)
        or source.resolve() != source
        or not source.is_dir()
    ):
        raise ConfigurationError(f"Missing or escaping checkout source: {source}")
    if find_git_root(source) != root:
        raise ConfigurationError(f"Ambiguous repository for {source}")
    paths = _git(
        root,
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
        "--git-dir",
        "--show-toplevel",
        "HEAD",
        "--symbolic-full-name",
        "HEAD",
    ).splitlines()
    if len(paths) != 5 or Path(paths[2]).resolve() != root:
        raise ConfigurationError(f"Ambiguous Git identity for {root}")
    common, admin, _, head, ref = paths
    if ref == "HEAD":
        ref = head
    return CheckoutContext(
        name,
        _hash(str(Path(common).resolve())),
        _hash(str(Path(admin).resolve())),
        ref,
        head,
        relative,
        "",
        "unavailable",
        root,
    )


def _key(ctx: CheckoutContext) -> str:
    return _hash("\0".join((ctx.repository_id, ctx.worktree_id, ctx.ref)))


def _digest(ctx: CheckoutContext, collection: Path) -> str:
    reader = _read(collection / "manifest.json")["reader"]
    digest = sha256(json.dumps(reader, sort_keys=True).encode())
    source = ctx.root / ctx.source_path
    excluded = set(reader.get("excludedDirs", ())) | {".git", ".indexed"}

    def fail(error: OSError) -> None:
        raise error

    # Include ignored files conservatively. Global Git excludes can hide files
    # actually read by the connector. Never let such edits bypass validation.
    for directory, dirs, names in os.walk(source, onerror=fail):
        dirs[:] = sorted(set(dirs) - excluded)
        for name in sorted(names):
            file = Path(directory) / name
            if file.is_symlink() and not file.resolve().is_relative_to(source):
                raise ConfigurationError(f"Symlink in checkout source: {file}")
            if not file.is_file():
                continue
            digest.update(os.fsencode(file.relative_to(source)) + b"\0")
            with file.open("rb") as stream:
                digest.update(file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def _read(path: Path) -> dict[str, Any]:
    try:
        if path.is_symlink():
            raise ValueError
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, ValueError) as exc:
        raise ConfigurationError(f"Unreadable checkout metadata {path}") from exc


def _save(store: Path, data: dict[str, Any]) -> None:
    temporary = store / uuid4().hex
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(store / _INDEX)


def is_managed(collection: Path) -> bool:
    store = collection / _STORE
    if store.is_symlink() or (store.exists() and collection.is_symlink()):
        raise ConfigurationError(f"Unsafe checkout store {store}")
    return store.exists()


@contextmanager
def _lock(
    path: Path, *, shared: bool = False, blocking: bool = True
) -> Generator[None, None, None]:
    if path.is_symlink():
        raise ConfigurationError(f"Unsafe lock {path}")
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            msvcrt.locking(lock.fileno(), mode, 1)
        else:
            import fcntl

            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(lock.fileno(), mode if blocking else mode | fcntl.LOCK_NB)
        yield


def _generation(collection: Path, generation: str) -> Path:
    if not re.fullmatch("[0-9a-f]{32}", generation):
        raise ConfigurationError("Invalid checkout generation")
    parent = collection / _STORE / generation
    directory = parent / collection.name
    if parent.is_symlink() or directory.is_symlink():
        raise ConfigurationError(f"Unsafe checkout generation {directory}")
    return directory


CheckoutSnapshot = tuple[CheckoutContext, str]


def generation_directory(collection: Path, generation: str) -> Path:
    """Where one checkout's version of a managed collection is stored."""
    return _generation(collection, generation)


def _same_loose_ref(workspace: Path, ctx: CheckoutContext) -> bool:
    """Poll ordinary loose refs cheaply. Writers always verify using Git."""
    admin = ctx.root / ".git"
    source = ctx.root / ctx.source_path
    if not ctx.ref.startswith("refs/heads/") or _hash(str(admin)) != ctx.worktree_id:
        return False
    try:
        ref = admin / ctx.ref
        return (
            admin.is_dir()
            and admin.resolve() == admin
            and ref.resolve() == ref
            and not (admin / "HEAD").is_symlink()
            and (admin / "HEAD").read_bytes().strip() == b"ref: " + os.fsencode(ctx.ref)
            and ref.read_bytes().strip() == ctx.head.encode()
            and source.is_dir()
            and source.resolve() == source
            and find_git_root(workspace) == find_git_root(source) == ctx.root
        )
    except OSError:
        return False


def checkout_snapshot(
    workspace: Path, collection: Path, *, observed: CheckoutContext | None = None
) -> CheckoutSnapshot:
    if not is_managed(collection):
        raise ConfigurationError("Missing checkout store")
    return _snapshot(
        workspace, collection, _read(collection / _STORE / _INDEX), observed
    )


def _snapshot(
    workspace: Path,
    collection: Path,
    data: dict[str, Any],
    observed: CheckoutContext | None = None,
) -> CheckoutSnapshot:
    ctx = _located(workspace, collection, data, observed)
    row = data["bindings"].get(_key(ctx))
    digest = _digest(ctx, collection)
    if not row:
        return ctx, digest
    state = "stale"
    if (
        row["head"] == ctx.head
        and row["root"] == str(ctx.root)
        and row["digest"] == digest
    ):
        state = "active"
    return replace(ctx, generation=row["generation"], freshness=state), digest


def _located(
    workspace: Path,
    collection: Path,
    data: dict[str, Any],
    observed: CheckoutContext | None = None,
) -> CheckoutContext:
    """This checkout's identity, ownership checked; freshness is not judged."""
    if (
        observed is not None
        and observed.collection_id == collection.name
        and observed.source_path == data["source"]
        and _same_loose_ref(workspace, observed)
    ):
        ctx = replace(observed, generation="", freshness="unavailable")
    else:
        try:
            ctx = _identity(workspace, collection.name, data["source"])
        except ConfigurationError:
            # Another repository may not have the source folder at all.
            root = find_git_root(workspace)
            if root and not _owns_checkout(data, root):
                raise _foreign_error(collection) from None
            raise
    if not _owns(data, ctx.repository_id, ctx.root):
        raise _foreign_error(collection)
    return ctx


def _owns(data: dict[str, Any], repository_id: str, root: Path) -> bool:
    return repository_id == data["repository"] or bool(
        data["remote"] and _remote(root) == data["remote"]
    )


def _owns_checkout(data: dict[str, Any], root: Path) -> bool:
    common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return _owns(data, _hash(str(Path(common).resolve())), root)


def _foreign_error(collection: Path) -> CheckoutRepositoryError:
    return CheckoutRepositoryError(
        f"Collection {collection.name} belongs to a different repository. "
        "Only that repository can update it or use its history and navigation."
    )


def reads_foreign(workspace: Path | None, collection: Path) -> bool:
    """Whether ``workspace`` may only read ``collection``, built by another repository.

    A workspace that declares the name itself is in conflict, not a reader.
    """
    if (data := _read_index(collection)) is None:
        return False
    workspace = workspace or Path.cwd()
    if (root := find_git_root(workspace)) and _owns_checkout(data, root):
        return False
    definition = find_definition(workspace)
    return definition is None or collection.name not in {
        source.name for source in load_definition(definition).sources
    }


def _read_index(collection: Path) -> dict[str, Any] | None:
    """The bindings, ``None`` if unmanaged; a swap of ``collection`` is waited out."""
    with reading(collection):
        if not is_managed(collection):
            return None
        return _read(collection / _STORE / _INDEX)


def _latest(collection: Path, data: dict[str, Any]) -> CheckoutContext:
    """The owner's most recent build, preferring checkouts that still exist."""
    built = []
    with reading(collection):
        for row in data["bindings"].values():
            manifest = _generation(collection, row["generation"]) / "manifest.json"
            try:
                when = datetime.fromisoformat(_read(manifest)["updatedTime"])
            except ConfigurationError, KeyError, TypeError, ValueError:
                continue
            built.append((not row["pending"], when, row["generation"], row))
    if not built:
        raise ConfigurationError(
            f"Collection {collection.name} has no built version. "
            "Update it in the repository that built it."
        )
    row = max(built, key=lambda item: item[:3])[3]
    return CheckoutContext(
        collection.name,
        row["repository"],
        row["worktree"],
        row["ref"],
        row["head"],
        data["source"],
        row["generation"],
        "foreign",
        Path(row["root"]),
    )


def resolve_checkout(
    workspace: Path | None, collection: Path
) -> CheckoutContext | None:
    if not is_managed(collection):
        return None
    return checkout_snapshot(workspace or Path.cwd(), collection)[0]


def locate_checkout(workspace: Path, collection: Path) -> CheckoutContext | None:
    """``resolve_checkout`` without hashing the source; freshness is unset."""
    if not is_managed(collection):
        return None
    return _located(workspace, collection, _read(collection / _STORE / _INDEX))


@contextmanager
def lease_checkout(
    workspace: Path | None, collection: Path, *, read_foreign: bool = False
) -> Generator[tuple[Path, CheckoutContext | None], None, None]:
    """Hold this checkout's version of ``collection``.

    ``read_foreign`` lets another repository hold the owner's latest version; its
    context is ``foreign`` and its ``root`` is the owner's, not the caller's.
    """
    try:
        ctx = resolve_checkout(workspace, collection)
    except ConfigurationError as exc:
        # Asked only on failure, so the owner pays nothing for it.
        if not reads_foreign(workspace, collection):
            raise
        if not read_foreign:
            raise _foreign_error(collection) from exc
        if (data := _read_index(collection)) is None:
            raise
        ctx = _latest(collection, data)
    if ctx is None:
        yield collection, None
        return
    if ctx.freshness not in ("active", "foreign"):
        error = ConfigurationError(
            f"Checkout index {collection.name} is {ctx.freshness}. Run indexed index update {collection.name}."
        )
        error.stale_checkout = True
        raise error
    directory = _generation(collection, ctx.generation)
    with ExitStack() as stack:
        try:
            stack.enter_context(_lock(directory.parent / "lease", shared=True))
            if (
                not (directory / "manifest.json").is_file()
                or _read(directory.parent / "owner.json").get("id") != ctx.generation
            ):
                raise ConfigurationError("Checkout generation unavailable")
        except FileNotFoundError as exc:
            raise ConfigurationError("Checkout generation unavailable") from exc
        yield directory, ctx


def initialize_checkout(workspace: Path, collection: Path, build: _BUILD) -> None:
    """Called inside a private staging root before the logical collection is published."""
    source = Path(_read(collection / "manifest.json")["reader"]["basePath"])
    root = find_git_root(workspace)
    if not root or not source.is_relative_to(root):
        raise ConfigurationError(f"Source {source} is outside the Git workspace")
    relative = str(source.relative_to(root))
    ctx = _identity(root, collection.name, relative)
    store = collection / _STORE
    store.mkdir()
    _save(
        store,
        {
            "source": relative,
            "repository": ctx.repository_id,
            "remote": _remote(root),
            "bindings": {},
            "retired": [],
        },
    )
    refresh_checkout(workspace, collection, build)


def refresh_checkout(
    workspace: Path,
    collection: Path,
    build: _BUILD,
    *,
    expected: CheckoutSnapshot | None = None,
    active: Callable[[], bool] = lambda: True,
) -> bool:
    """Serialize writers without blocking readers of the previous generation."""
    if not is_managed(collection):
        raise ConfigurationError("Missing checkout store")
    store = collection / _STORE
    with _lock(store / "writer"):
        data = _read(store / _INDEX)
        for _ in range(2):
            current, digest = _snapshot(workspace, collection, data)
            if expected is not None and (
                (current, digest) != expected
                or current.freshness == "active"
                or not active()
            ):
                return False
            previous = (
                _generation(collection, current.generation)
                if current.generation
                and data["bindings"][_key(current)]["root"] == str(current.root)
                else None
            )
            ctx = replace(current, generation=uuid4().hex, freshness="active")
            directory = _generation(collection, ctx.generation)
            directory.parent.mkdir()
            published = False
            try:
                history = build(ctx, directory, previous)
                if not (directory / "manifest.json").is_file():
                    raise ConfigurationError("Missing checkout manifest")
                if (
                    _identity(workspace, collection.name, ctx.source_path)
                    != replace(ctx, generation="", freshness="unavailable")
                    or _digest(ctx, collection) != digest
                ):
                    if expected is not None:
                        return False
                    continue
                (directory.parent / "owner.json").write_text(
                    json.dumps({"id": ctx.generation})
                )
                data["bindings"][_key(ctx)] = {
                    "ref": ctx.ref,
                    "root": str(ctx.root),
                    "repository": ctx.repository_id,
                    "worktree": ctx.worktree_id,
                    "head": ctx.head,
                    "digest": digest,
                    "generation": ctx.generation,
                    "history": history,
                    "pending": False,
                }
                if current.generation:
                    data["retired"].append(current.generation)
                if not active():
                    return False
                _save(store, data)
                published = True
                return True
            finally:
                if not published:
                    shutil.rmtree(directory.parent)
        raise ConfigurationError("Checkout changed twice while indexing. Retry update.")


def _collect(collection: Path, generation: str) -> bool:
    directory = _generation(collection, generation)
    parent = directory.parent
    if not parent.exists():
        return True
    if not any(parent.iterdir()):
        parent.rmdir()
        return True
    if _read(parent / "owner.json").get("id") != generation:
        raise ConfigurationError(f"Unowned generation {generation}")
    try:
        with _lock(parent / "lease", blocking=False):
            if directory.exists():
                shutil.rmtree(directory)
    except BlockingIOError:
        return False
    locks = parent / ".indexed-locks"
    if locks.is_dir() and not locks.is_symlink():
        shutil.rmtree(locks)
    if any(p.name not in {"lease", "owner.json"} for p in parent.iterdir()):
        return False
    (parent / "lease").unlink(missing_ok=True)
    (parent / "owner.json").unlink()
    parent.rmdir()
    return True


def reconcile(repository: Path, collection: Path) -> None:
    """Require two independent successful Git inventories before automatic retirement."""
    if not is_managed(collection):
        return
    store = collection / _STORE
    with _lock(store / "writer"):
        data = _read(store / _INDEX)
        repo = _identity(repository, collection.name, ".")
        refs = set(
            _git(
                repo.root, "for-each-ref", "--format=%(refname)", "refs/heads/"
            ).splitlines()
        )
        inventory = _git(repo.root, "worktree", "list", "--porcelain", "-z")
        if not inventory or not refs:
            return
        trees = {}
        for record in inventory.rstrip("\0").split("\0\0"):
            path, *flags = record.split("\0")
            if not path.startswith("worktree "):
                return
            trees[path[9:]] = flags
        for key, row in list(data["bindings"].items()):
            if row["repository"] != repo.repository_id:
                continue
            flags = trees.get(row["root"])
            if flags is None:
                # A moved tree may retain its administrative identity.
                if any(
                    not Path(p).is_dir()
                    or _identity(Path(p), collection.name, ".").worktree_id
                    == row["worktree"]
                    for p in trees
                ):
                    continue
                missing = True
            elif not Path(row["root"]).is_dir() or any(
                s.startswith(("locked", "prunable")) for s in flags
            ):
                continue
            else:
                missing = (
                    row["ref"].startswith("refs/heads/") and row["ref"] not in refs
                )
            if row["pending"] and missing:
                data["retired"].append(row["generation"])
                del data["bindings"][key]
            else:
                row["pending"] = missing
        _save(store, data)
        active = {r["generation"] for r in data["bindings"].values()}
        data["retired"] = [
            g for g in data["retired"] if g in active or not _collect(collection, g)
        ]
        _save(store, data)


def inspect_checkouts(workspace: Path, collection: Path) -> list[dict[str, Any]]:
    if (data := _read_index(collection)) is None:
        return []
    try:
        ctx, _ = _snapshot(workspace, collection, data)
    except ConfigurationError:
        ctx = None
        if reads_foreign(workspace, collection):
            latest = _latest(collection, data).generation
            return [
                {
                    **row,
                    "status": "read-only"
                    if row["generation"] == latest
                    else "inactive",
                }
                for row in data["bindings"].values()
            ]
    rows = []
    for row in data["bindings"].values():
        status = "inactive"
        if row["pending"]:
            status = "pending deletion"
        elif ctx and row["generation"] == ctx.generation:
            status = ctx.freshness
        rows.append({**row, "status": status})
    if not ctx or not ctx.generation:
        rows.append(
            {
                "root": str(workspace),
                "ref": ctx.ref if ctx else None,
                "status": "unavailable",
            }
        )
    return rows
