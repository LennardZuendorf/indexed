"""Client and single-owner startup for a private, per-store local search worker."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._runtime_wire import receive, same_user, send, send_descriptors
from .errors import CoreV2Error

_START_TIMEOUT = 6.0
_FAILED_RETRY_SECONDS = 60
_STOPPED = {"running": False, "ready": False, "pid": None, "searches": 0}
_UNAVAILABLE = (OSError, ValueError, RecursionError, RuntimeError)


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError("Unsafe runtime directory")


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Endpoint:
    root: Path
    model: str
    path: Path
    generation: str


class _ModelChanged(ConnectionError):
    """The previous model owner has drained and released its store."""


def _endpoint(root: Path, model: str) -> Endpoint:
    from .model_cache import _get_hf_cache_dir, _model_repo_id
    from .runtime_search import identity

    if sys.platform not in ("darwin", "linux") or os.getuid() != os.geteuid():
        raise PermissionError
    if any(
        os.getenv(key)
        for key in (
            "CODEX_SANDBOX",
            "APP_SANDBOX_CONTAINER_ID",
            "FLATPAK_ID",
            "SNAP",
            "SANDBOX_CONTAINER_ID",
        )
    ):
        raise PermissionError
    if root.is_symlink() or not root.is_dir():
        raise PermissionError
    root = root.resolve(strict=True)
    model = _model_repo_id(model)
    directory = Path("/tmp") / f"indexed-{os.geteuid()}"
    cache = _get_hf_cache_dir().resolve()
    key = _digest(str(root), str(cache), sys.executable, str(Path.home()))
    snapshot = identity(model)
    generation = ""
    if snapshot:
        from indexed.utils.version import installed_version

        info = Path(__file__).stat()
        generation = _digest(
            2, key, model, installed_version(), snapshot, info.st_ino, info.st_mtime_ns
        )
    return Endpoint(root, model, directory / f"{key}.sock", generation)


def _launch(endpoint: Endpoint) -> None:
    """Pass the flock to the child across exec, avoiding a startup race."""
    import fcntl

    from .model_cache import _get_hf_cache_dir

    if not endpoint.generation:
        raise ValueError("No compatible model")
    path = endpoint.path
    _private_dir(path.parent)
    lock = path.with_suffix(".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise PermissionError
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if (
            os.read(fd, 64) == b"failed:" + endpoint.generation.encode()
            and 0 <= time.time() - os.fstat(fd).st_mtime < _FAILED_RETRY_SECONDS
        ):
            raise ConnectionError("Model warm-up recently failed")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        env = {
            "HOME": str(Path.home()),
            "HF_HUB_CACHE": str(_get_hf_cache_dir().resolve()),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
        }
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-m",
                "indexed.core._runtime_worker",
                str(fd),
                str(endpoint.root),
                endpoint.model,
                endpoint.generation,
            ],
            env=env,
            cwd="/",
            pass_fds=(fd,),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=process.wait, daemon=True).start()
        os.write(fd, str(process.pid).encode())
    finally:
        os.close(fd)


def start(root: Path, model: str) -> None:
    """Start asynchronously. Failure is handled by local search at request time."""
    try:
        _launch(_endpoint(root, model))
    except _UNAVAILABLE:
        return


def _owner(endpoint: Endpoint) -> int | None:
    """A PID is meaningful only while the launcher or worker owns the lock."""
    import fcntl

    lock = endpoint.path.with_suffix(".lock")
    try:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            # The launcher may still be starting the process.
            value = os.read(fd, 24)
            return int(value) if value.isdigit() else 0
        return None
    finally:
        os.close(fd)


def _connect(endpoint: Endpoint, stream: socket.socket) -> None:
    _private_dir(endpoint.path.parent)
    info = endpoint.path.lstat()
    if (
        not stat.S_ISSOCK(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError
    stream.settimeout(0.3)
    stream.connect(str(endpoint.path))
    if not same_user(stream):
        raise PermissionError


def _call(
    endpoint: Endpoint,
    operation: str,
    payload: dict[str, Any] | None = None,
    descriptors: list[int] | None = None,
) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX) as stream:
        try:
            _connect(endpoint, stream)
        except (FileNotFoundError, ConnectionRefusedError):
            if operation == "status":
                raise
            if operation == "search":
                _launch(endpoint)
            deadline = time.monotonic() + _START_TIMEOUT
            while True:
                if _owner(endpoint) is None:
                    raise ConnectionError
                time.sleep(0.025)
                try:
                    _connect(endpoint, stream)
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if time.monotonic() >= deadline:
                        raise TimeoutError from None
        greeting = receive(stream, 10.0 if operation == "stop" else 0.5)
        if greeting.get("protocol") != 2:
            raise ValueError("Incompatible runtime")
        compatible = greeting.get("generation") == endpoint.generation
        if operation == "search" and not compatible:
            if greeting.get("model") == endpoint.model:
                raise ValueError("Runtime model or installation changed")
            send(stream, {"operation": "stop", "payload": None})
            if _stopped(endpoint, receive(stream, 1)):
                raise _ModelChanged
            raise ConnectionError
        stream.settimeout(1.0)
        send(stream, {"operation": operation, "payload": payload})
        if operation == "search":
            send_descriptors(stream, descriptors or [])
        reply = receive(stream, 10.0 if operation == "search" else 1.0)
        if operation == "status" and not compatible:
            reply["ready"] = False
        return reply


def request(
    root: Path, model: str, payload: dict[str, Any], descriptors: list[int]
) -> dict[str, Any] | None:
    """Only transport failures and unsupported requests permit local fallback."""
    try:
        endpoint = _endpoint(root, model)
        if not endpoint.generation:
            return None
        try:
            reply = _call(endpoint, "search", payload, descriptors)
        except _ModelChanged:
            reply = _call(endpoint, "search", payload, descriptors)
    except _UNAVAILABLE:
        return None
    if isinstance(reply.get("error"), str):
        raise CoreV2Error(reply["error"])
    result = reply.get("result")
    return result if isinstance(result, dict) else None


def status(root: Path, model: str) -> dict[str, Any]:
    try:
        endpoint = _endpoint(root, model)
        try:
            return _call(endpoint, "status")
        except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
            pid = _owner(endpoint)
            if pid:
                return {**_STOPPED, "running": True, "pid": pid}
    except _UNAVAILABLE:
        pass
    return _STOPPED.copy()


def _stopped(endpoint: Endpoint, reply: dict[str, Any]) -> bool:
    if reply.get("stopped") is not True or not isinstance(reply.get("pid"), int):
        return False
    deadline = time.monotonic() + 1
    while _owner(endpoint) == reply["pid"]:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def stop(root: Path, model: str) -> bool:
    try:
        endpoint = _endpoint(root, model)
        return _stopped(endpoint, _call(endpoint, "stop"))
    except _UNAVAILABLE:
        return False
