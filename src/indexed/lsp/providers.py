"""Isolated, deadline-bound LSP sessions for opt-in local language providers."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from itertools import count
from pathlib import Path
import subprocess
from threading import Event, Lock, Thread
import time
from typing import Any

from indexed.protocols.developer import CheckoutContext
from indexed.config import provider_environment
from indexed.protocols.navigation import workspace_path
from indexed.utils.git_meta import head_commit

from . import protocol
from .positions import python_offset, utf16_length

LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescriptreact",
}
METHODS = {
    "workspace/symbol": "workspaceSymbolProvider",
    "textDocument/documentSymbol": "documentSymbolProvider",
    "textDocument/hover": "hoverProvider",
    "textDocument/definition": "definitionProvider",
    "textDocument/declaration": "declarationProvider",
    "textDocument/implementation": "implementationProvider",
    "textDocument/typeDefinition": "typeDefinitionProvider",
    "textDocument/references": "referencesProvider",
    "textDocument/completion": "completionProvider",
    "textDocument/signatureHelp": "signatureHelpProvider",
    "textDocument/rename": "renameProvider",
    "textDocument/prepareRename": "renameProvider",
    "textDocument/formatting": "documentFormattingProvider",
    "textDocument/codeAction": "codeActionProvider",
    "textDocument/prepareCallHierarchy": "callHierarchyProvider",
    "callHierarchy/incomingCalls": "callHierarchyProvider",
    "callHierarchy/outgoingCalls": "callHierarchyProvider",
}


def checked_edit(
    root: Path,
    edit: dict,
    versions: dict[str, int],
    texts: dict[str, str] | None = None,
) -> dict:
    """Only return versioned in-project text edits that require client review."""
    if "changes" in edit and "documentChanges" in edit:
        raise ValueError("Ambiguous workspace edit")
    changes: list[dict[str, Any]] | None = edit.get("documentChanges")
    if changes is None:
        changes = [
            {"textDocument": {"uri": uri}, "edits": items}
            for uri, items in edit["changes"].items()
        ]
    documents = []
    for change in changes:
        if "kind" in change:
            raise ValueError("File operations unsupported")
        document = change["textDocument"]
        uri = document["uri"]
        workspace_path(root, uri)
        expected = versions.get(uri)
        if type(expected) is not int or (texts is not None and uri not in texts):
            raise ValueError("Workspace edit requires a live document")
        lines = texts[uri].split("\n") if texts is not None else None
        for item in change["edits"]:
            bounds = item.get("range")
            if not isinstance(bounds, dict) or not isinstance(item.get("newText"), str):
                raise ValueError("Malformed text edit")
            points = []
            for key in ("start", "end"):
                point = bounds.get(key)
                if not isinstance(point, dict):
                    raise ValueError("Malformed edit range")
                line, character = point.get("line"), point.get("character")
                if (
                    type(line) is not int
                    or type(character) is not int
                    or line < 0
                    or character < 0
                ):
                    raise ValueError("Invalid edit position")
                if lines is not None:
                    if line >= len(lines):
                        raise ValueError("Edit outside document")
                    text = lines[line].removesuffix("\r")
                    if (
                        utf16_length(text[: python_offset(text, character)])
                        != character
                    ):
                        raise ValueError("Invalid UTF-16 position")
                points.append((line, character))
            if points[0] > points[1]:
                raise ValueError("Reversed edit range")
        if document.get("version") is not None and document["version"] != expected:
            raise ValueError("Stale workspace edit")
        edits = [
            {
                "range": item["range"],
                "newText": item["newText"],
                "annotationId": "review",
            }
            for item in change["edits"]
        ]
        documents.append(
            {"textDocument": {"uri": uri, "version": expected}, "edits": edits}
        )
    return {
        "documentChanges": documents,
        "changeAnnotations": {
            "review": {"label": "Review Indexed changes", "needsConfirmation": True}
        },
    }


class Provider:
    """One trusted executable per root and language, with a concurrent framed reader."""

    def __init__(
        self,
        executable: Path,
        root: Path,
        *,
        diagnostic: Callable[[dict], None] | None = None,
        timeout: float = 25,
    ):
        if not executable.is_absolute():
            raise ValueError("Language server must have an absolute executable path")
        self.root = root.resolve()
        self.timeout = timeout
        self.diagnostic = diagnostic
        self._counter = count(1)
        self._write_lock = Lock()
        self._pending: dict[int, Future[Any]] = {}
        self._process = subprocess.Popen(
            [str(executable), "--stdio"],
            cwd=self.root,
            env=provider_environment(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()
        self.folder = {"uri": self.root.as_uri(), "name": self.root.name}
        try:
            result = self.request(
                "initialize",
                {
                    "processId": None,
                    "rootUri": self.root.as_uri(),
                    "workspaceFolders": [self.folder],
                    "capabilities": {
                        "general": {"positionEncodings": ["utf-16"]},
                        "workspace": {
                            "workspaceFolders": True,
                            "workspaceEdit": {"documentChanges": True},
                        },
                        "textDocument": {
                            "publishDiagnostics": {"versionSupport": True},
                            "callHierarchy": {},
                            "hover": {"contentFormat": ["markdown", "plaintext"]},
                            "documentSymbol": {
                                "hierarchicalDocumentSymbolSupport": True
                            },
                            "rename": {"prepareSupport": True},
                            "codeAction": {
                                "codeActionLiteralSupport": {
                                    "codeActionKind": {"valueSet": ["quickfix"]}
                                }
                            },
                        },
                    },
                },
            )
            self.capabilities = result["capabilities"]
            if self.capabilities.get("positionEncoding", "utf-16") != "utf-16":
                raise ValueError("Provider does not use UTF-16")
            self.info = result.get("serverInfo", {})
            self.notify("initialized", {})
            # Pyright awaits initial settings before serving navigation.
            self.notify("workspace/didChangeConfiguration", {"settings": {}})
        except BaseException:
            self.close(force=True)
            raise

    def _send(self, frame: dict) -> None:
        with self._write_lock:
            stream = self._process.stdin
            if stream is None or stream.closed:
                raise BrokenPipeError("Provider closed")
            protocol.write_message(stream, frame)

    def notify(self, method: str, params: dict) -> None:
        self._send(protocol.notification(method, params))

    def _read(self) -> None:
        stream = self._process.stdout
        assert stream is not None
        try:
            while (frame := protocol.read_message(stream)) is not None:
                method = frame.get("method")
                params = frame.get("params", {})
                if method and "id" in frame:
                    if method == "workspace/configuration":
                        result = [None] * len(params["items"])
                    elif method == "workspace/workspaceFolders":
                        result = [self.folder]
                    else:
                        self._send(
                            protocol.error_response(
                                frame["id"],
                                protocol.METHOD_NOT_FOUND,
                                "Unsupported client request",
                            )
                        )
                        continue
                    self._send(protocol.response(frame["id"], result))
                elif method == "textDocument/publishDiagnostics" and self.diagnostic:
                    self.diagnostic(params)
                elif not method and (future := self._pending.get(frame.get("id"))):
                    if not future.done():
                        future.set_result(frame)
        except OSError, ValueError, KeyError, protocol.RpcError:
            pass
        finally:
            for future in self._pending.copy().values():
                if not future.done():
                    future.set_exception(BrokenPipeError("Language provider stopped"))

    def request(self, method: str, params: dict, cancel: Event | None = None) -> Any:
        capability = METHODS.get(method)
        if capability and self.capabilities.get(capability) in (None, False):
            raise protocol.RpcError(
                protocol.METHOD_NOT_FOUND, "Unsupported provider method: " + method
            )
        request_id = next(self._counter)
        future = self._pending[request_id] = Future()
        until = time.monotonic() + self.timeout
        try:
            self._send({**protocol.notification(method, params), "id": request_id})
            while not future.done():
                if (cancel and cancel.is_set()) or time.monotonic() >= until:
                    self.notify("$/cancelRequest", {"id": request_id})
                    raise protocol.RpcError(
                        -32800, "Provider request cancelled or timed out"
                    )
                try:
                    future.result(timeout=0.05)
                except TimeoutError:
                    continue
            response = future.result()
            if "error" in response:
                error = response["error"]
                raise protocol.RpcError(error["code"], error["message"])
            return response["result"]
        finally:
            self._pending.pop(request_id, None)

    def close(self, *, force: bool = False) -> None:
        if self._process.poll() is None and not force:
            with suppress(
                OSError, ValueError, protocol.RpcError, subprocess.TimeoutExpired
            ):
                self.timeout = 1
                self.request("shutdown", {})
                self.notify("exit", {})
                self._process.wait(timeout=1)
        if self._process.poll() is None:
            self._process.kill()
        self._process.wait()
        self._reader.join(timeout=1)
        if self._process.stdin:
            # A dead provider leaves unsent bytes that close() cannot flush.
            with suppress(BrokenPipeError):
                self._process.stdin.close()
        if self._process.stdout:
            self._process.stdout.close()


def navigate_file(
    context: CheckoutContext,
    position: dict,
    relation: str,
    limits: dict | None = None,
    *,
    executable: str,
    allow: Callable[[Path], bool],
) -> dict:
    """Open disk-backed documents for a CLI or MCP navigation request."""
    from indexed.core.engine import navigate

    root = context.root
    path = workspace_path(root, position["uri"])
    if not allow(path):
        raise ValueError("File outside collection policy")
    language = LANGUAGES.get(path.suffix)
    if not language or not executable:
        return {"edges": [], "continuation": "unsupported"}
    if context.head and head_commit(str(root)) != context.head:
        return {"edges": [], "continuation": "stale"}
    try:
        provider = Provider(Path(executable), root)
    except OSError, ValueError, protocol.RpcError:
        return {"edges": [], "continuation": "failed", "error": "Provider unavailable"}
    opened: dict[Path, str] = {}

    def request(method: str, params: dict) -> Any:
        document = params.get("textDocument")
        if document:
            current = workspace_path(root, document["uri"])
            if not allow(current):
                raise ValueError("File outside collection policy")
            if current not in opened:
                text = current.read_text(encoding="utf-8")
                opened[current] = text
                provider.notify(
                    "textDocument/didOpen",
                    {
                        "textDocument": {
                            **document,
                            "languageId": LANGUAGES[current.suffix],
                            "version": 1,
                            "text": text,
                        }
                    },
                )
        return provider.request(method, params)

    try:
        result = navigate(
            context, position, relation, limits, request=request, allow=allow
        )
        if (context.head and head_commit(str(root)) != context.head) or any(
            file.read_text(encoding="utf-8") != text for file, text in opened.items()
        ):
            return {"edges": [], "continuation": "stale"}
        return result
    except protocol.RpcError as exc:
        return {
            "edges": [],
            "continuation": "unsupported"
            if exc.code == protocol.METHOD_NOT_FOUND
            else "failed",
            "error": exc.message,
        }
    finally:
        provider.close()
