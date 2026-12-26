"""The commands that the link gaps tell a user to run.

A command is built only from values that survive a shell and a Markdown code span.
Contracts: docs/spec/features/knowledge-graph/design.md.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from indexed.config import get_collections_path, get_global_root
from indexed.protocols.developer import CheckoutContext

_SUBCOMMANDS = {
    "localFiles": "files",
    "jira": "jira",
    "jiraCloud": "jira",
    "confluence": "confluence",
    "confluenceCloud": "confluence",
    "outline": "outline",
    "notion": "notion",
    "github": "github",
}
#: subcommand -> (manifest key, option); a list value repeats the option.
_OPTIONS = {
    "files": (("basePath", "--path"), ("excludePatterns", "--exclude")),
    "jira": (("baseUrl", "--url"), ("query", "--query")),
    "confluence": (("baseUrl", "--url"), ("query", "--query")),
    "outline": (("baseUrl", "--url"), ("collectionIds", "--collection-id")),
    "notion": (
        ("pageIds", "--page-id"),
        ("databaseIds", "--database-id"),
        ("excludeIds", "--exclude-id"),
    ),
    "github": (("repos", "--repo"), ("project", "--project"), ("labels", "--label")),
}


def _command(words: list[str], *, local: bool) -> str | None:
    """``words`` as one `code span`, or ``None`` if a value cannot be shown in one."""
    if any("`" in word or not word.isprintable() for word in words):
        return None
    prefix = ["indexed", "--local"] if local else ["indexed"]
    return f"`{shlex.join([*prefix, *words])}`"


def _create_words(name: str, reader: dict[str, Any], kind: str) -> list[str]:
    words = ["index", "create", kind, "--collection", name]
    for key, option in _OPTIONS[kind]:
        value = reader.get(key)
        for item in value if isinstance(value, list) else [value]:
            if item:
                words += [option, str(item)]
    # Only what differs from the command's own default is spelled out.
    if kind == "files":
        include = reader.get("includePatterns") or ["*"]
        if include != ["*"]:
            words += [word for item in include for word in ("--include", str(item))]
        if reader.get("respectGitignore") is False:
            words.append("--no-gitignore")
        if reader.get("failFast") is True:
            words.append("--fail-fast")
    elif kind == "confluence" and "readAllComments" in reader:
        every = reader["readAllComments"]
        words.append("--read-all-comments" if every else "--first-level-comments")
    elif kind == "outline":
        if reader.get("includeAttachments") is False:
            words.append("--no-include-attachments")
        if reader.get("ocrEnabled") is False:
            words.append("--no-ocr")
    elif kind == "github":
        if reader.get("host") not in (None, "github.com"):
            words += ["--host", str(reader["host"])]
        if reader.get("state") not in (None, "all"):
            words += ["--state", str(reader["state"])]
        if reader.get("includePullRequests") is True:
            words.append("--include-pull-requests")
    return words


def is_local_store(collections_path: str, workspace: Path | None) -> bool:
    """Whether this is the workspace's own store, which commands must name."""
    store = Path(collections_path).resolve()
    own = (workspace or Path.cwd()) / ".indexed" / "data" / "collections"
    shared = get_collections_path(get_global_root())
    return store == own.resolve() and store != shared.resolve()


def update_advice(collection: str, *, local: bool) -> str:
    update = _command(["index", "update", collection], local=local)
    return f"run {update}" if update else "update the collection"


def rebuild_advice(
    name: str,
    reader: dict[str, Any],
    *,
    checkout: CheckoutContext | None,
    local: bool,
) -> str:
    """How to build ``name`` again from the source its manifest records."""
    kind = _SUBCOMMANDS.get(str(reader.get("type")))
    create = None
    if checkout is not None:
        path = str(checkout.root / checkout.source_path)
        words = _create_words(name, {**reader, "basePath": path}, "files")
        create = _command([*words, "--checkout-index"], local=False)
    elif kind is not None:
        create = _command(_create_words(name, reader, kind), local=False)
    if create is None:
        inspect = _command(["index", "inspect", name], local=local)
        return f"see its source with {inspect} and create it again"
    # ``create`` takes ``--local`` itself; the other commands take the group's.
    if local:
        create = f"{create[:-1]} --local`"
    if checkout is None:
        return f"run {create}"
    remove = _command(["index", "remove", name], local=local)
    return f"run {remove} then {create}"


def enable_history_advice(collection: str, *, local: bool) -> str:
    enable = _command(["config", "set", "developer.history", "true"], local=False)
    update = _command(["index", "update", collection], local=local)
    return f"run {enable} and then {update}"


def not_managed_advice(collection: str, *, local: bool) -> str:
    words = ["index", "create", "files", "--collection", f"{collection}-code"]
    words += ["--path", ".", "--checkout-index", *(["--local"] if local else [])]
    create = _command(words, local=False)
    said = f"{collection} is not a managed code collection"
    return f"{said}; from the repository root run {create}" if create else said


__all__ = [
    "enable_history_advice",
    "is_local_store",
    "not_managed_advice",
    "rebuild_advice",
    "update_advice",
]
