"""Trust rules for repository config and dotenv files.

Remote settings and credentials count only from ``~/.indexed`` and from the
environment the user started with. A workspace dotenv therefore loads only the
credentials the product reads and ``INDEXED__*``, and never a variable that
could choose, reroute or intercept a connection, or run code in a subprocess.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from dotenv import dotenv_values
from loguru import logger

from .path_utils import delete_by_path, get_by_path, set_by_path
from .source_declarations import CREDENTIAL_ENV_VARS
from .storage import get_env_path, get_global_root

#: Config sections that name where content goes.
REMOTE_SECTIONS = ("core.v2.embedding", "core.v2.storage")
#: Connector fields that can choose where or how credentials travel.
CONNECTOR_ROUTES = (
    "sources.confluence.url",
    "sources.github.graphql_url",
    "sources.github.host",
    "sources.github.verify_ssl",
    "sources.jira.url",
    "sources.outline.url",
    "sources.outline.verify_ssl",
    "sources.slack.url",
)
#: Embedding providers that run on this machine.
LOCAL_PROVIDERS = frozenset({"local"})
#: Their fields that do not decide the destination.
_NOT_DESTINATION = {"model_name", "batch_size", "vector_store"}

# Routing and TLS variables, the SDKs' own settings, and PG* for libpq/asyncpg.
_PROTECTED = re.compile(
    r"^(HTTP|HTTPS|ALL|NO|GRPC|FTP)_PROXY$"
    r"|^(SSL_CERT_FILE|SSL_CERT_DIR|SSLKEYLOGFILE|REQUESTS_CA_BUNDLE|CURL_CA_BUNDLE"
    r"|GRPC_DEFAULT_SSL_ROOTS_FILE_PATH|OPENSSL_CONF|NETRC|HOME|USERPROFILE"
    r"|HF_ENDPOINT|PYTHONPATH|PYTHONHOME|PYTHONSTARTUP|LD_PRELOAD|LD_LIBRARY_PATH)$"
    r"|^(OPENAI|AZURE|AWS|BOTO|BOTOCORE|COHERE|CO_API|VOYAGE|GEMINI|GOOGLE|GCE"
    r"|CLOUDSDK|MISTRAL|OLLAMA|FASTEMBED|QDRANT|MILVUS|ZILLIZ|WEAVIATE"
    r"|SUPABASE)_"
    r"|^PG[A-Z]+$|^DYLD_"
    r"|^INDEXED_(?!_).*(KEY|PASSWORD|TOKEN|SECRET)$"
)
# The credentials the product reads; with INDEXED__*, all a repository may set.
_REPOSITORY_ENV = frozenset({"HF_TOKEN"}).union(
    variable
    for keys in CREDENTIAL_ENV_VARS.values()
    for pairs in keys.values()
    for variable, _ in pairs
)
_warned: set[tuple[str, str]] = set()


def is_protected(name: str) -> bool:
    """True for a variable a workspace dotenv must not set."""
    upper = name.upper()
    if upper.startswith("INDEXED__"):
        # Split like the env layer does, which drops empty segments.
        parts = [p.lower() for p in upper[len("INDEXED__") :].split("__") if p]
        path = ".".join(parts)
        return path in CONNECTOR_ROUTES or any(
            path.startswith(section) or section.startswith(path)
            for section in REMOTE_SECTIONS
        )
    return bool(_PROTECTED.search(upper))


def _allowed_from_repository(name: str) -> bool:
    if is_protected(name):
        return False
    if name in _REPOSITORY_ENV:
        return True
    if not name.startswith("INDEXED__"):
        return False
    # A source table says where a token is sent; `developer` can name a command.
    parts = [p for p in name.upper().removeprefix("INDEXED__").split("__") if p]
    return parts[:1] not in (["SOURCES"], ["DEVELOPER"])


def load_env_file(path: Path, *, protected_only: bool = False) -> None:
    """Add ``path``'s variables to the environment without overriding any.

    Only ``~/.indexed/.env`` may set any variable; every other file may come
    with a cloned repository. ``interpolate=False`` keeps a secret containing
    ``${...}`` intact (C4).
    """
    if not path.exists():
        return
    trusted = path.resolve() == get_env_path(get_global_root()).resolve()
    ignored: list[str] = []
    for name, value in dotenv_values(path, interpolate=False).items():
        if value is None or name in os.environ:
            continue
        if not trusted and not _allowed_from_repository(name):
            ignored.append(name)
        elif not protected_only or is_protected(name):
            os.environ[name] = value
    _report(path, ignored)


def trusted_connector_routes(
    data: dict[str, Any], global_config: Mapping[str, Any], path: Path
) -> dict[str, Any]:
    """Remove local connector routes and return the user's routes for those sources."""
    routes: dict[str, Any] = {}
    ignored: list[str] = []
    for key in CONNECTOR_ROUTES:
        section = key.rpartition(".")[0]
        if not isinstance(get_by_path(data, section), dict):
            continue
        local = get_by_path(data, key)
        trusted = get_by_path(global_config, key)
        if local is not None and local != trusted:
            ignored.append(key)
        delete_by_path(data, key)
        if trusted is not None:
            set_by_path(routes, key, trusted)
    _report(path, ignored, "your shell or ~/.indexed/config.toml")
    return routes


def _report(
    path: Path, ignored: list[str], remedy: str = "your shell or ~/.indexed/.env"
) -> None:
    fresh = [n for n in ignored if (str(path), n) not in _warned]
    _warned.update((str(path), n) for n in fresh)
    if fresh:
        logger.warning(
            "Ignored {} from {}: set it in {} instead.",
            ", ".join(sorted(fresh)),
            path,
            remedy,
        )


def destination(section: str, values: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Where ``section`` sends content; ``None`` when it stays on this machine."""
    if section == "core.v2.embedding":
        remote = values.get("provider", "local") not in LOCAL_PROVIDERS
    else:
        remote = bool(values.get("url"))
    if not remote:
        return None
    return {k: v for k, v in values.items() if k not in ("model_name", "batch_size")}


def opts_in(key: str, value: Any) -> bool:
    """True when writing ``value`` at ``key`` could choose a destination."""
    section, _, name = key.rpartition(".")
    if section not in REMOTE_SECTIONS or name in _NOT_DESTINATION:
        return False
    return value not in (None, "", *LOCAL_PROVIDERS)
