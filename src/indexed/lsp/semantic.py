"""An opt-in semantic LSP session. Each language and checkout gets a private provider."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import subprocess
from threading import Event, Lock
from typing import Any, BinaryIO

from indexed.config import provider_environment
from indexed.protocols.navigation import workspace_path
from indexed.utils.git_meta import head_commit, repo_toplevel
from . import protocol
from .history import TrailFor, buffer_differs, hover_format, with_history
from .open_graph import INFO, GraphOpener, command_arguments, is_reply
from .positions import utf16_length
from .providers import LANGUAGES, METHODS, Provider, checked_edit


def _snapshot(root: Path) -> tuple[str | None, str | None]:
    from indexed.utils.git_meta import _run

    if not repo_toplevel(str(root)):
        return None, None
    return head_commit(str(root)), _run(str(root), "symbolic-ref", "-q", "HEAD")


def _format(binary: Path, path: Path, text: str) -> list[dict]:
    if not binary.is_absolute():
        raise ValueError("Formatter requires absolute path")
    args = (
        ["format", "--isolated", "--stdin-filename", str(path), "-"]
        if path.suffix in {".py", ".pyi"}
        else ["--no-config", "--no-editorconfig", "--stdin-filepath", str(path)]
    )
    result = subprocess.run(
        [str(binary), *args],
        input=text,
        env=provider_environment(),
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    if result.stdout == text:
        return []
    lines = text.split("\n")
    return [
        {
            "newText": result.stdout,
            "range": {
                "start": {"line": 0, "character": 0},
                "end": {"line": len(lines) - 1, "character": utf16_length(lines[-1])},
            },
        }
    ]


def _validate_targets(root: Path, value: Any) -> None:
    if isinstance(value, list):
        for item in value:
            _validate_targets(root, item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {"uri", "targetUri"}:
                workspace_path(root, item)
            else:
                _validate_targets(root, item)


class SemanticServer:
    def __init__(
        self,
        servers: dict[str, Path],
        formatters: dict[str, Path],
        roots: list[Path],
        writer: BinaryIO,
        trail_for: TrailFor | None = None,
    ):
        self.trail_for = trail_for
        self.content_format = "markdown"
        self.servers = servers
        self.formatters = formatters
        self.allowed = [root.resolve() for root in roots]
        self.writer = writer
        self.output_lock = Lock()
        self.processes: dict[tuple[Path, str], Provider] = {}
        self.snapshots: dict[Path, tuple] = {}
        self.versions: dict[str, int] = {}
        self.texts: dict[str, str] = {}
        self.shutdown = False
        self.diagnostics = False
        self.review_edits = False
        self.graph = GraphOpener(trail_for, self._send)
        self.stack = ExitStack()

    def _send(self, frame: dict) -> None:
        with self.output_lock:
            protocol.write_message(self.writer, frame)

    def _diagnostic(self, root: Path, params: dict) -> None:
        uri = params.get("uri")
        expected = self.versions.get(uri)
        if (
            not self.diagnostics
            or expected is None
            or params.get("version", expected) != expected
        ):
            return
        try:
            _validate_targets(root, params)
            if self.snapshots[root] == _snapshot(root):
                self._send(
                    protocol.notification("textDocument/publishDiagnostics", params)
                )
        except ValueError, TypeError:
            return

    def _root(self, uri: str) -> Path:
        found = []
        for root in self.snapshots:
            try:
                workspace_path(root, uri)
            except ValueError:
                continue
            found.append(root)
        if len(found) != 1:
            raise ValueError("Expected one owning workspace")
        return found[0]

    def _initialize(self, params: dict) -> dict:
        folders = params.get("workspaceFolders") or [
            {"uri": params.get("rootUri") or self.allowed[0].as_uri()}
        ]
        caps = params.get("capabilities", {})
        self.content_format = hover_format(caps)
        self.diagnostics = "publishDiagnostics" in caps.get("textDocument", {})
        edits = caps.get("workspace", {}).get("workspaceEdit", {})
        self.review_edits = bool(
            edits.get("documentChanges") and "changeAnnotationSupport" in edits
        )
        result: dict[str, Any] = {
            "positionEncoding": "utf-16",
            "textDocumentSync": {"openClose": True, "change": 1, "save": True},
        }
        for folder in folders:
            uri = folder["uri"]
            for allowed in self.allowed:
                try:
                    root = workspace_path(allowed, uri)
                    break
                except ValueError:
                    continue
            else:
                raise ValueError("Workspace outside configured roots")
            if any(
                root.is_relative_to(r) or r.is_relative_to(root) for r in self.snapshots
            ):
                raise ValueError("Overlapping workspaces")
            self.snapshots[root] = _snapshot(root)
            for lang, binary in self.servers.items():
                try:
                    provider = Provider(
                        binary,
                        root,
                        diagnostic=lambda params, r=root: self._diagnostic(r, params),
                    )
                except (OSError, ValueError, protocol.RpcError) as exc:
                    self._send(
                        protocol.notification(
                            "window/logMessage",
                            {
                                "type": 1,
                                "message": f"{lang} provider unavailable: {exc}",
                            },
                        )
                    )
                    continue
                self.stack.callback(provider.close)
                self.processes[root, lang] = provider
                for capability in set(METHODS.values()):
                    value = provider.capabilities.get(capability)
                    if value in (None, False):
                        continue
                    if (
                        capability in {"renameProvider", "codeActionProvider"}
                        and not self.review_edits
                    ):
                        continue
                    if isinstance(value, dict):
                        value = {
                            k: v
                            for k, v in value.items()
                            if k
                            in {
                                "triggerCharacters",
                                "retriggerCharacters",
                                "prepareProvider",
                                "codeActionKinds",
                            }
                        }
                    result[capability] = value or True
                if lang in self.formatters:
                    result["documentFormattingProvider"] = True
        if not self.processes:
            raise protocol.RpcError(-32002, "No language provider initialized")
        self.graph.declare(caps)
        result.update(self.graph.capabilities())
        return {"capabilities": result, "serverInfo": {"name": "indexed"}}

    def _document(
        self, provider: Provider | None, method: str, params: dict, uri: str
    ) -> None:
        document = params["textDocument"]
        if method == "textDocument/didClose":
            self.versions.pop(uri, None)
            self.texts.pop(uri, None)
            if self.diagnostics:
                self._send(
                    protocol.notification(
                        "textDocument/publishDiagnostics",
                        {"uri": uri, "diagnostics": []},
                    )
                )
        elif method != "textDocument/didSave":
            version = document["version"]
            if type(version) is not int or (
                uri in self.versions and version <= self.versions[uri]
            ):
                return
            if method == "textDocument/didChange":
                changes = params["contentChanges"]
                if (
                    uri not in self.versions
                    or len(changes) != 1
                    or "range" in changes[0]
                ):
                    return
                text = changes[0]["text"]
            else:
                text = document["text"]
            if method == "textDocument/didOpen" and uri in self.versions:
                return
            if not isinstance(text, str):
                return
            self.versions[uri] = version
            self.texts[uri] = text
        if provider is not None:
            provider.notify(method, params)

    def _request(self, method: str, params: dict, cancel: Event) -> Any:
        if self.shutdown:
            raise ValueError("Server shutting down")
        if method == "initialize":
            if self.snapshots:
                raise protocol.RpcError(protocol.INVALID_REQUEST, "Already initialized")
            try:
                return self._initialize(params)
            except Exception:
                self.stack.close()
                self.processes.clear()
                self.snapshots.clear()
                raise
        if not self.processes:
            raise protocol.RpcError(protocol.SERVER_NOT_INITIALIZED, "Initialize first")
        if method == "shutdown":
            self.shutdown = True
            return None
        if method == "workspace/symbol":
            symbols = []
            for (root, _), provider in self.processes.items():
                self._fresh(root)
                for symbol in provider.request(method, params, cancel) or []:
                    try:
                        _validate_targets(root, symbol)
                    except ValueError:
                        continue
                    symbols.append(symbol)
            return symbols
        if method == "workspace/executeCommand" and self.graph.enabled:
            return self._open_graph(params)
        if method not in METHODS and method not in DOCUMENT_EVENTS:
            raise protocol.RpcError(protocol.METHOD_NOT_FOUND, "Unsupported method")
        doc = params.get("textDocument") or params["item"]
        uri = doc["uri"]
        root = self._root(uri)
        self._fresh(root)
        path = workspace_path(root, uri)
        lang = LANGUAGES.get(path.suffix, "").removesuffix("react")
        provider = self.processes.get((root, lang))
        # Line history needs no provider, so buffers are tracked for every file.
        offers_graph = method == "textDocument/codeAction" and self.graph.enabled
        history_only = (
            offers_graph
            or method in DOCUMENT_EVENTS
            or (method == "textDocument/hover" and self.trail_for is not None)
        )
        if provider is None and not history_only:
            raise protocol.RpcError(protocol.METHOD_NOT_FOUND, "Provider unavailable")
        if method.startswith("textDocument/did"):
            self._document(provider, method, params, uri)
            return None
        if "version" in doc and self.versions.get(uri) != doc["version"]:
            raise protocol.RpcError(-32801, "Stale document version")
        editing = method in {
            "textDocument/rename",
            "textDocument/prepareRename",
            "textDocument/codeAction",
        }
        if editing and not self.review_edits and not offers_graph:
            raise protocol.RpcError(
                protocol.METHOD_NOT_FOUND, "Client lacks edit previews"
            )
        ours: list[dict] = []
        if offers_graph and not buffer_differs(path, self.texts.get(uri)):
            ours = self.graph.actions(params)
        # The provider is asked only for actions it has and the client can preview.
        if offers_graph and not (
            provider is not None
            and self.review_edits
            and provider.capabilities.get("codeActionProvider")
        ):
            return ours
        if provider is None:
            return self._with_history(None, path, uri, params)
        _validate_targets(root, params)
        result: Any
        if method == "textDocument/formatting" and lang in self.formatters:
            result = _format(self.formatters[lang], path, self.texts[uri])
        else:
            try:
                result = provider.request(method, params, cancel)
            except Exception:
                if method != "textDocument/hover" or self.trail_for is None:
                    raise
                self._still_wanted(root, cancel)
                history = self._with_history(None, path, uri, params)
                self._still_wanted(root, cancel)
                if history is None:
                    raise
                return history
        self._still_wanted(root, cancel)
        if method == "textDocument/rename" and isinstance(result, dict):
            return checked_edit(root, result, self.versions, self.texts)
        if method == "textDocument/codeAction":
            return [
                {
                    **action,
                    "edit": checked_edit(
                        root, action["edit"], self.versions, self.texts
                    ),
                }
                for action in (result or [])
                if "edit" in action and "command" not in action
            ] + ours
        _validate_targets(root, result)
        if method == "textDocument/hover":
            return self._with_history(result, path, uri, params)
        return result

    def _open_graph(self, params: dict) -> None:
        uri, line = command_arguments(params)
        root = self._root(uri)
        self._fresh(root)
        if buffer_differs(workspace_path(root, uri), self.texts.get(uri)):
            self.graph.tell(INFO, "indexed: Save the file, then open the graph again")
            return
        self.graph.open(uri, line)

    def _with_history(self, hover: Any, path: Path, uri: str, params: dict) -> Any:
        if buffer_differs(path, self.texts.get(uri)):
            return hover
        return with_history(
            hover, self.trail_for, uri, params.get("position"), self.content_format
        )

    def _still_wanted(self, root: Path, cancel: Event) -> None:
        self._fresh(root)
        if cancel.is_set():
            raise protocol.RpcError(-32800, "Cancelled")

    def _fresh(self, root: Path) -> None:
        if _snapshot(root) != self.snapshots[root]:
            raise protocol.RpcError(
                -32801, "Checkout changed. Restart the language server."
            )

    def serve(self, reader: BinaryIO) -> int:
        active: dict[Any, Event] = {}

        def dispatch(frame: dict, event: Event):
            request_id = frame.get("id")
            try:
                method = frame["method"]
                if "id" not in frame and method not in DOCUMENT_EVENTS:
                    return
                if "id" in frame and method in DOCUMENT_EVENTS:
                    raise ValueError("Expected document notification")
                result = self._request(method, frame.get("params") or {}, event)
                answer = protocol.response(request_id, result)
            except protocol.RpcError as exc:
                answer = protocol.error_response(request_id, exc.code, exc.message)
            except (TypeError, KeyError, ValueError, AttributeError) as exc:
                answer = protocol.error_response(
                    request_id, protocol.INVALID_PARAMS, str(exc)
                )
            except Exception:
                answer = protocol.error_response(
                    request_id, protocol.INTERNAL_ERROR, "Language provider unavailable"
                )
            if "id" in frame:
                active.pop(request_id, None)
                self._send(answer)

        exited = False
        with self.stack, ThreadPoolExecutor(max_workers=1) as tasks:
            while True:
                try:
                    frame = protocol.read_message(reader)
                except protocol.RpcError as exc:
                    self._send(protocol.error_response(None, exc.code, exc.message))
                    if exc.fatal:
                        break
                    continue
                if frame is None:
                    break
                method = frame.get("method")
                if is_reply(frame):
                    self.graph.reply(frame)
                    continue
                if not isinstance(method, str) or not isinstance(
                    frame.get("id"), (str, int, type(None))
                ):
                    self._send(
                        protocol.error_response(
                            None, protocol.INVALID_REQUEST, "Invalid request"
                        )
                    )
                    continue
                if method == "exit":
                    exited = True
                    break
                if method == "$/cancelRequest":
                    params = frame.get("params")
                    request_id = params.get("id") if isinstance(params, dict) else None
                    if isinstance(request_id, (int, str)) and (
                        cancel := active.get(request_id)
                    ):
                        cancel.set()
                    continue
                if method in {"textDocument/didChange", "textDocument/didClose"}:
                    for event in active.copy().values():
                        event.set()
                event = Event()
                if "id" in frame:
                    active[frame["id"]] = event
                tasks.submit(dispatch, frame, event)
        return 0 if self.shutdown and exited else 1


DOCUMENT_EVENTS = {
    "textDocument/didOpen",
    "textDocument/didClose",
    "textDocument/didChange",
    "textDocument/didSave",
}
