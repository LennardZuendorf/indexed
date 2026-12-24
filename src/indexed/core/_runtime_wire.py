"""One bounded JSON request per local stream, with OS peer credentials."""

from __future__ import annotations

import json
import os
import socket
import struct
import sys
import time
from contextlib import contextmanager
from typing import Any, Generator

_MAX_BYTES = 16 * 1024 * 1024
_LENGTH = struct.Struct("!I")
MAX_DESCRIPTORS = 120


def send_descriptors(stream: socket.socket, descriptors: list[int]) -> None:
    """Send an explicit descriptor count with the kernel's SCM_RIGHTS message."""
    count = len(descriptors)
    if not 0 < count <= MAX_DESCRIPTORS:
        raise ValueError("Invalid runtime descriptor count")
    if socket.send_fds(stream, [bytes([count])], descriptors) != 1:
        raise ConnectionError


@contextmanager
def receive_descriptors(stream: socket.socket) -> Generator[list[int], None, None]:
    data, descriptors, flags, _ = socket.recv_fds(stream, 1, MAX_DESCRIPTORS)
    try:
        if (
            not descriptors
            or flags & socket.MSG_CTRUNC
            or data != bytes([len(descriptors)])
        ):
            raise ValueError("Incomplete runtime descriptors")
        for fd in descriptors:
            os.set_inheritable(fd, False)
        yield descriptors
    finally:
        for fd in descriptors:
            os.close(fd)


def same_user(stream: socket.socket) -> bool:
    if sys.platform == "darwin":
        # LOCAL_PEERCRED returns xucred (version, effective uid, ...).
        raw = stream.getsockopt(0, getattr(socket, "LOCAL_PEERCRED", 1), 256)
        version, uid = struct.unpack_from("=II", raw)
        return version == 0 and uid == os.geteuid()
    if sys.platform == "linux":
        raw = stream.getsockopt(
            socket.SOL_SOCKET, getattr(socket, "SO_PEERCRED", 17), 12
        )
        _, uid, _ = struct.unpack("=iII", raw)
        return uid == os.geteuid()
    return False


def send(stream: socket.socket, message: dict[str, Any]) -> None:
    data = json.dumps(message, allow_nan=False, ensure_ascii=False).encode()
    if len(data) > _MAX_BYTES:
        raise ValueError("Runtime message too large")
    stream.sendall(_LENGTH.pack(len(data)) + data)


def receive(stream: socket.socket, timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout

    def read(size: int) -> bytearray:
        data = bytearray()
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            stream.settimeout(remaining)
            block = stream.recv(min(size - len(data), 65536))
            if not block:
                raise ConnectionError
            data.extend(block)
        return data

    (size,) = _LENGTH.unpack(read(_LENGTH.size))
    if size > _MAX_BYTES:
        raise ValueError("Runtime message too large")
    value = json.loads(read(size))
    if not isinstance(value, dict):
        raise ValueError("Expected runtime message")
    return value
