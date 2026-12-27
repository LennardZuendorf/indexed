"""The ``indexed.openGraph`` code action: a line's trail as a page the client opens.

Contracts: docs/spec/features/knowledge-graph/tech.md § LSP.
"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import os
from pathlib import Path
import tempfile
from typing import Any

from loguru import logger

from indexed.config import get_caches_path, get_global_root
from indexed.config.developer import get_developer_config

from . import protocol
from .history import TrailFor

COMMAND = "indexed.openGraph"
TITLE = "indexed: open graph for this line"

# Pages hold private titles, so old ones do not pile up.
KEPT_PAGES = 20

# LSP MessageType.
WARNING, INFO = 2, 3


def _encodes(uri: str) -> bool:
    """A lone surrogate would break the frame that echoes the URI."""
    try:
        uri.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _history_enabled() -> bool:
    """An invalid ``developer.history`` leaves the action off, never ends a session."""
    try:
        return get_developer_config().history
    except Exception as error:  # noqa: BLE001 - any config fault
        logger.warning(f"developer.history cannot be read: {error!r}")
        return False


def command_arguments(params: Any) -> tuple[str, int]:
    """``(uri, one-based line)`` of an ``executeCommand``; ``ValueError`` otherwise."""
    if not isinstance(params, dict) or params.get("command") != COMMAND:
        raise ValueError("Unknown command")
    arguments = params.get("arguments")
    if isinstance(arguments, list) and len(arguments) == 2:
        uri, line = arguments
        if (
            isinstance(uri, str)
            and uri
            and _encodes(uri)
            and type(line) is int
            and line >= 1
        ):
            return uri, line
    raise ValueError(f"{COMMAND} takes a document URI and a one-based line")


def _write_page(uri: str, line: int, html: str) -> Path:
    """Write ``html`` where only this user can read it, outside any repository."""
    directory = get_caches_path(get_global_root()) / "graphs"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    # The URI is client input, so it names the file only through a digest.
    name = hashlib.sha256(f"{uri}\0{line}".encode("utf-8", "replace")).hexdigest()
    target = directory / f"trail-{name[:24]}.html"
    handle, temporary = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(html)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    _prune(directory)
    return target


def _prune(directory: Path) -> None:
    """Keep the newest pages; one that cannot be read or removed is left."""
    pages = []
    for page in directory.glob("trail-*.html"):
        try:
            pages.append((page.stat().st_mtime_ns, page))
        except OSError:
            continue
    for _, page in sorted(pages, reverse=True)[KEPT_PAGES:]:
        try:
            page.unlink()
        except OSError:
            continue


class GraphOpener:
    """The action, its command and the client's answers to ``showDocument``."""

    def __init__(
        self, trail_for: TrailFor | None, send: Callable[[dict[str, Any]], None]
    ) -> None:
        self.trail_for = trail_for
        self.send = send
        self.enabled = False
        self._sent = 0
        # Request id -> page, until the client answers.
        self._pending: dict[str, Path] = {}

    def declare(self, capabilities: Any) -> bool:
        """Whether to advertise: history is on and the client can show a page."""
        try:
            support = capabilities["window"]["showDocument"]["support"]
        except KeyError, TypeError:
            support = False
        self.enabled = (
            self.trail_for is not None and support is True and _history_enabled()
        )
        return self.enabled

    def capabilities(self) -> dict[str, Any]:
        """The server capabilities to add; empty unless ``declare`` enabled it."""
        if not self.enabled:
            return {}
        return {
            "codeActionProvider": True,
            "executeCommandProvider": {"commands": [COMMAND]},
        }

    def actions(self, params: Any) -> list[dict[str, Any]]:
        """Our command for the first line of the requested range, if it applies."""
        try:
            uri = params["textDocument"]["uri"]
            line = params["range"]["start"]["line"]
            only = params.get("context", {}).get("only")
        except KeyError, TypeError, AttributeError:
            return []
        # A command has no kind, so a request for certain kinds excludes it.
        if (
            not self.enabled
            or only
            or not isinstance(uri, str)
            or not uri.startswith("file://")
            or not _encodes(uri)
            or type(line) is not int
            or line < 0
            or not _history_enabled()
        ):
            return []
        return [{"title": TITLE, "command": COMMAND, "arguments": [uri, line + 1]}]

    def open(self, uri: str, line: int) -> None:
        """Draw the trail of the line and ask the client to show it."""
        try:
            trail = self.trail_for(uri, line) if self.trail_for else None
            if trail is None:
                self.tell(INFO, f"indexed: no line history for {uri}")
                return
            from indexed.core.engine import render_html

            page = _write_page(uri, line, render_html(trail))
        except Exception as error:  # noqa: BLE001 - one command must not end the session
            logger.warning(f"Graph unavailable: {error!r}")
            self.tell(WARNING, f"indexed: could not draw the graph for {uri}")
            return
        self._sent += 1
        request_id = f"indexed/show/{self._sent}"
        self._pending[request_id] = page
        self.send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "window/showDocument",
                "params": {"uri": page.as_uri(), "external": True, "takeFocus": True},
            }
        )

    def reply(self, frame: dict[str, Any]) -> None:
        """Take the client's answer; a refused page is named so it can be opened."""
        request_id = frame.get("id")
        if not isinstance(request_id, str):
            return
        page = self._pending.pop(request_id, None)
        result = frame.get("result")
        shown = isinstance(result, dict) and result.get("success") is True
        if page is not None and not shown:
            self.tell(INFO, f"indexed: open the graph at {page}")

    def tell(self, kind: int, message: str) -> None:
        self.send(
            protocol.notification(
                "window/showMessage", {"type": kind, "message": message}
            )
        )


def is_reply(frame: dict[str, Any]) -> bool:
    """A response has a ``result`` or an ``error`` and no ``method``."""
    return "method" not in frame and ("result" in frame or "error" in frame)


__all__ = ["COMMAND", "GraphOpener", "command_arguments", "is_reply"]
