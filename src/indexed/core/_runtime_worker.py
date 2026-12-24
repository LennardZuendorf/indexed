"""Serialized local search worker. Invoked with an inherited startup lock."""

from __future__ import annotations

import os
import socket
import stat
import sys
from pathlib import Path
from typing import Any

from ._runtime_wire import receive, receive_descriptors, same_user, send
from .runtime_transport import Endpoint, _endpoint


def _remove_stale(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
        raise PermissionError
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(0.2)
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            if path.lstat().st_ino == info.st_ino:
                path.unlink()
            return
        raise FileExistsError("Live runtime already owns the endpoint")


def _serve(listener: socket.socket, endpoint: Endpoint) -> None:
    from .runtime_search import execute

    searches = 0
    listener.settimeout(15)
    while True:
        try:
            stream, _ = listener.accept()
        except TimeoutError:
            if _endpoint(endpoint.root, endpoint.model) != endpoint:
                return
            continue
        with stream:
            try:
                if not same_user(stream):
                    continue
                if _endpoint(endpoint.root, endpoint.model) != endpoint:
                    return
                stream.settimeout(1)
                send(
                    stream,
                    {
                        "protocol": 2,
                        "generation": endpoint.generation,
                        "model": endpoint.model,
                    },
                )
                message = receive(stream, 1)
                operation = message.get("operation")
                payload = message.get("payload")
                if set(message) != {"operation", "payload"}:
                    continue
                if operation == "stop" and payload is None:
                    send(stream, {"stopped": True, "pid": os.getpid()})
                    return
                if operation == "status" and payload is None:
                    send(
                        stream,
                        {
                            "running": True,
                            "ready": True,
                            "pid": os.getpid(),
                            "searches": searches,
                        },
                    )
                elif operation == "search" and isinstance(payload, dict):
                    reply: dict[str, Any]
                    with receive_descriptors(stream) as descriptors:
                        try:
                            result = execute(
                                endpoint.root, endpoint.model, payload, descriptors
                            )
                            if result is not None:
                                searches += 1
                            reply = {"result": result}
                        except Exception as exc:
                            reply = {"error": str(exc)}
                    stream.settimeout(1)
                    send(stream, reply)
            except (OSError, ValueError, TypeError, RecursionError):
                # A disconnected or malformed client cannot end another session.
                continue


def main() -> None:
    import fcntl

    from .runtime_search import warm

    fd, root, model, generation = sys.argv[1:]
    endpoint = _endpoint(Path(root), model)
    path = endpoint.path
    if not generation or generation != endpoint.generation:
        return
    if not os.path.samestat(os.fstat(int(fd)), path.with_suffix(".lock").lstat()):
        return
    fcntl.flock(int(fd), fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.set_inheritable(int(fd), False)
    os.umask(0o077)
    _remove_stale(path)
    if not warm(model):
        os.pwrite(int(fd), b"failed:" + generation.encode(), 0)
        return
    if endpoint != _endpoint(Path(root), model):
        return
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        inode = path.lstat().st_ino
        try:
            listener.listen(8)
            _serve(listener, endpoint)
        finally:
            if path.exists() and path.lstat().st_ino == inode:
                path.unlink()
            os.close(int(fd))


if __name__ == "__main__":
    main()
