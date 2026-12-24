"""Origins the user let ``indexed init`` send a token to.

Kept under the global root only: nothing a repository can commit, and no
``config.toml`` or environment value, can add to it.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .storage import get_global_root

_FILENAME = "trusted_hosts.json"
_DEFAULT_PORTS = {"http": 80, "https": 443}


def origin_of(url: str) -> str:
    """``scheme://host[:port]``, lowercased, without a default port."""
    parts = urlsplit(url.strip())
    scheme, host = parts.scheme.lower(), parts.hostname
    if scheme not in _DEFAULT_PORTS or not host:
        raise ValueError("expected an http or https URL with a host")
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    if port is None or port == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def parse_trust_host(value: str) -> str:
    """The origin named by ``host[:port]`` (https) or ``http(s)://host[:port]``."""
    url = value if "://" in value else f"https://{value}"
    parts = urlsplit(url)
    if (
        any(char.isspace() for char in value)
        or parts.path not in ("", "/")
        or any(mark in value for mark in "@?#\\")
        or parts.port == 0
    ):
        raise ValueError("expected host[:port] or http(s)://host[:port]")
    return origin_of(url)


class TrustedHosts:
    """The stored approvals; an unreadable or malformed file holds none."""

    def __init__(self) -> None:
        self.path: Path = get_global_root() / _FILENAME

    def origins(self) -> set[str]:
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return set()
        if not isinstance(stored, list) or not all(isinstance(o, str) for o in stored):
            return set()
        return set(stored)

    def add(self, origin: str) -> None:
        """Write aside and swap, so a failed write keeps the earlier approvals."""
        origins = sorted(self.origins() | {origin})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=_FILENAME)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(origins, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)


__all__ = ["TrustedHosts", "origin_of", "parse_trust_host"]
