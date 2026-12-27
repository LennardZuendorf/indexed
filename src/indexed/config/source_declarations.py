"""The ``[sources]`` tables of a ``version = 2`` ``indexed.toml``, as data.

``config`` imports no connector, so the key table lives here and a test holds it
to the connector schemas. No message prints a value from the file.
"""

from __future__ import annotations

import errno
import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal, Mapping

from indexed.utils.duration import parse_interval

from .collection_names import STABLE_ID, is_valid_collection_name, may_hold_password
from .errors import WorkspaceSelectionError

#: Type -> (required keys, optional keys), besides ``type``.
SOURCE_KEYS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "files": (
        frozenset({"path"}),
        frozenset({"include", "exclude", "respect_gitignore"}),
    ),
    "github": (frozenset({"repos"}), frozenset({"url"})),
    "jira": (frozenset({"url", "query"}), frozenset()),
    "confluence": (frozenset({"url", "query"}), frozenset()),
    "outline": (frozenset(), frozenset({"url"})),
    "notion": (
        frozenset(),
        frozenset({"pages", "databases", "exclude", "database_filters"}),
    ),
    "slack": (
        frozenset({"channels"}),
        frozenset({"max_age_days", "max_threads", "include_files"}),
    ),
}


def _atlassian(server_prefix: str) -> dict[str, tuple[tuple[str, str], ...]]:
    token = (
        ("ATLASSIAN_TOKEN", "Cloud"),
        (f"{server_prefix}_TOKEN", "Server"),
    )
    return {
        "token": token,
        "api_token": token,
        "email": (("ATLASSIAN_EMAIL", "Cloud"),),
        "login": ((f"{server_prefix}_LOGIN", "Server"),),
        "password": ((f"{server_prefix}_PASSWORD", "Server"),),
    }


#: Type -> credential key -> (variable, deployment) to set instead.
CREDENTIAL_ENV_VARS: dict[str, dict[str, tuple[tuple[str, str], ...]]] = {
    "github": {"token": (("GITHUB_TOKEN", ""),)},
    "jira": _atlassian("JIRA"),
    "confluence": _atlassian("CONF"),
    "outline": {"api_token": (("OUTLINE_API_TOKEN", ""),)},
    "notion": {"token": (("NOTION_TOKEN", ""),)},
    "slack": {"token": (("SLACK_TOKEN", ""),)},
}

_CREDENTIAL_KEYS = frozenset(
    key for keys in CREDENTIAL_ENV_VARS.values() for key in keys
)
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# `@`, `?` and `#` are refused on the raw string: they can carry a secret.
_URL = re.compile(
    r"https?://(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(?::([0-9]{1,5}))?"
    r"(?:/[^\s\\\x00-\x1f\x7f]*)?"
)
_HOST_LABEL = re.compile(r"(?!-)[A-Za-z0-9_-]{1,63}(?<!-)")


@dataclass(frozen=True)
class SourceDeclaration:
    """One ``[sources.<name>]`` table; ``options`` are as written in the file."""

    name: str
    type: str
    options: Mapping[str, Any]
    #: Seconds between refreshes. Not a build option: ``init`` must not compare it.
    refresh: int | Literal["off"] | None = None


def parse_sources(
    raw: object, *, path: Path, root: Path
) -> tuple[SourceDeclaration, ...]:
    """Validate ``[sources]`` of the file at ``path``; paths stay within ``root``."""
    if not isinstance(raw, dict):
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' needs 'sources' to hold "
            "[sources.<name>] tables."
        )
    return tuple(
        _parse_source(name, table, path=path, root=root) for name, table in raw.items()
    )


def _parse_source(
    name: str, table: object, *, path: Path, root: Path
) -> SourceDeclaration:
    # First, because every later message prints the name.
    if may_hold_password(name):
        raise WorkspaceSelectionError(
            f"Workspace definition '{path}' has a [sources.<name>] name of the form "
            "'user:password@host'; use a plain collection name."
        )
    usable = (
        is_valid_collection_name(name)
        and name == name.strip()
        and name.isprintable()
        and not STABLE_ID.match(name)
    )
    shown = name if usable else repr(name)
    where = f"Workspace definition '{path}': [sources.{shown}]"
    if not isinstance(table, dict):
        raise WorkspaceSelectionError(f"{where} must be a table.")
    kind = table.get("type")
    known = isinstance(kind, str) and kind in SOURCE_KEYS

    # Secrets first, so no later rule ever handles one.
    for key in table:
        if key in _CREDENTIAL_KEYS:
            raise WorkspaceSelectionError(
                f"{where} has credential key '{key}'; this file is committed, so "
                f"{_credential_remedy(key, kind if known else None)}."
            )
    if not usable:
        raise WorkspaceSelectionError(
            f"{where} is not a usable collection name: use a plain directory name "
            "without control characters or surrounding spaces, not a stable id."
        )
    if not isinstance(kind, str) or not known:
        raise WorkspaceSelectionError(
            f"{where} needs 'type' to be one of: {', '.join(SOURCE_KEYS)}."
        )

    required, optional = SOURCE_KEYS[kind]
    refresh = _refresh(table["refresh"], kind, where) if "refresh" in table else None
    options = {k: v for k, v in table.items() if k not in ("type", "refresh")}
    for key in options:
        if key not in required | optional:
            raise WorkspaceSelectionError(
                f"{where} has unknown key {key!r} for type '{kind}'; fix the "
                "spelling, or it may need a newer indexed."
            )
    for key in sorted(required - options.keys()):
        raise WorkspaceSelectionError(f"{where} needs '{key}' for type '{kind}'.")
    for key, value in options.items():
        expected = expected_value(key, value, path=path, root=root)
        if expected:
            raise WorkspaceSelectionError(f"{where} needs '{key}' to be {expected}.")
    return SourceDeclaration(name=name, type=kind, options=options, refresh=refresh)


def _refresh(value: object, kind: str, where: str) -> int | Literal["off"]:
    if kind == "files":
        raise WorkspaceSelectionError(
            f"{where} has 'refresh', which is for remote sources; a local folder "
            "is kept current by watching it (mcp.watch_enabled)."
        )
    if isinstance(value, str):
        if value.strip().lower() == "off":
            return "off"
        try:
            return int(parse_interval(value))
        except ValueError:  # worded below, without the value
            pass
    raise WorkspaceSelectionError(
        f"{where} needs 'refresh' to be 'off' or an interval like '30m', '6h' or "
        "'1d' of at least five minutes."
    )


def _credential_remedy(key: str, kind: str | None) -> str:
    types = [kind] if kind else list(CREDENTIAL_ENV_VARS)
    variables = dict.fromkeys(
        f"{variable} ({deployment})" if deployment else variable
        for type_ in types
        for variable, deployment in CREDENTIAL_ENV_VARS.get(type_, {}).get(key, ())
    )
    return f"set {' or '.join(variables)} instead" if variables else "remove it"


def expected_value(key: str, value: object, *, path: Path, root: Path) -> str | None:
    """What ``value`` should have been, or ``None`` when it is fine."""
    if key in ("max_age_days", "max_threads"):
        ok = type(value) is int and value >= 0
        return None if ok else "a whole number, 0 or more"
    if key == "channels":
        ok = isinstance(value, list) and value and all(map(_channel, value))
        return None if ok else "a non-empty list of channel names or IDs"
    if key in ("respect_gitignore", "include_files"):
        return None if isinstance(value, bool) else "true or false"
    if key == "database_filters":
        ok = isinstance(value, dict)
        ok = ok and all(isinstance(item, dict) for item in value.values())
        return None if ok else "a table of filter tables"
    if key in ("include", "exclude", "pages", "databases"):
        ok = isinstance(value, list) and all(map(_text, value))
        return None if ok else "a list of non-empty strings"
    if key == "repos":
        ok = isinstance(value, list) and value
        ok = ok and all(map(_repo, value))
        return None if ok else "a non-empty list of 'owner/name' strings"
    if not isinstance(value, str) or not value.strip():
        return "a non-blank string"
    if key == "url":
        ok = not any(mark in value for mark in "@?#") and _url(value)
        return None if ok else "'http(s)://host[:port][/path]' without '@', '?' or '#'"
    if key == "path" and not _inside(value, base=path.parent, root=root):
        return "a relative path, written with '/', that stays inside the repository"
    return None


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _channel(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip().lstrip("#").strip())


def _url(value: str) -> bool:
    match = _URL.fullmatch(value)
    if not match:
        return False
    host, port = match.groups()
    return _host(host) and (port is None or 0 < int(port) <= 65535)


def _host(host: str) -> bool:
    try:
        if host.startswith("["):
            IPv6Address(host[1:-1])
            return True
        labels = host.removesuffix(".").split(".")
        if labels[-1].isdigit():  # no top-level domain is a number
            IPv4Address(host)
    except ValueError:
        return False
    return all(map(_HOST_LABEL.fullmatch, labels))


def _repo(value: object) -> bool:
    if not isinstance(value, str) or not _REPO.fullmatch(value):
        return False
    return not {".", ".."} & set(value.split("/"))


def _inside(value: str, *, base: Path, root: Path) -> bool:
    """Whether ``value`` is a portable path under ``root``; it need not exist."""
    if (
        "\\" in value
        or "\0" in value
        or value.startswith("~")
        or PurePosixPath(value).is_absolute()
        or PureWindowsPath(value).drive
    ):
        return False
    try:
        resolved = (base / value).resolve()
        boundary = root.resolve()
        # Reject paths whose resolution is unstable.
        if resolved.resolve() != resolved:
            return False
    except OSError:
        return False
    try:
        resolved.stat()
    except OSError as exc:  # Non-strict resolution can leave a loop unresolved.
        if exc.errno == errno.ELOOP:
            return False
    return resolved.is_relative_to(boundary)
