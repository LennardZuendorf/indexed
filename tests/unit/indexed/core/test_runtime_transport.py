"""One private, single-owner process behind independent search clients."""

from __future__ import annotations

import os
import socket
import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from indexed.core import runtime_transport as runtime
from indexed.core.errors import CoreV2Error

pytestmark = pytest.mark.skipif(
    sys.platform not in ("darwin", "linux"), reason="Unix IPC"
)
MODEL = "all-MiniLM-L6-v2"


def test_restricted_client_never_starts(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_SANDBOX", "seatbelt")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("launched"))
    assert runtime.request(tmp_path, MODEL, {}, []) is None
    assert runtime.status(tmp_path, MODEL)["running"] is False
    assert runtime.stop(tmp_path, MODEL) is False


def test_reject_unsafe_directory(tmp_path):
    tmp_path.chmod(0o755)
    with pytest.raises(PermissionError):
        runtime._private_dir(tmp_path)
    assert tmp_path.stat().st_mode & 0o777 == 0o755


def test_frame_limits_and_invalid_json():
    client, server = socket.socketpair()
    with client, server:
        from indexed.core._runtime_wire import receive

        for data in (struct.pack("!I", 2**32 - 1), struct.pack("!I", 2) + b"[]"):
            client.sendall(data)
            with pytest.raises(ValueError):
                receive(server, 0.1)


# Keep the real process launch, IPC and locks, substituting only the expensive engine.
_STUB = """
import os, sys, runpy, types, time
from pathlib import Path
from indexed.core.errors import CoreV2Error
def warm(model):
    assert 'INDEXED_PRIVATE' not in os.environ
    assert os.environ['HF_HUB_OFFLINE'] == '1'
    assert Path.cwd() == Path('/')
    if model.endswith('failed'):
        return False
    if model.endswith('slow'):
        time.sleep(0.25)
    with (Path.home() / 'warms').open('a') as log:
        print(os.getpid(), file=log)
    return True
def execute(root, model, payload, descriptors):
    assert len(descriptors) == 1
    assert os.path.samestat(os.fstat(descriptors[0]), (root / "proof").stat())
    if 'error' in payload:
        raise CoreV2Error('domain error')
    return {'pid': os.getpid(), 'query': payload['query']}
sys.modules['indexed.core.runtime_search'] = types.SimpleNamespace(
    identity=lambda model: 'test', warm=warm, execute=execute)
runpy.run_module('indexed.core._runtime_worker', run_name='__main__')
"""


def send_query(root, model, payload):
    with (root / "proof").open("rb") as stream:
        return runtime.request(root, model, payload, [stream.fileno()])


@pytest.fixture
def worker(tmp_path, monkeypatch):
    if os.getenv("CODEX_SANDBOX"):
        pytest.skip("Unix sockets unavailable under sandbox")
    from indexed.core import runtime_search

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("INDEXED_PRIVATE", "test")
    monkeypatch.setattr(runtime_search, "identity", lambda model: "test")
    (tmp_path / "proof").touch()
    spawn = subprocess.Popen
    processes = []

    def launch(args, **kwargs):
        assert args[1:4] == ["-I", "-m", "indexed.core._runtime_worker"]
        child = spawn([args[0], "-I", "-c", _STUB, *args[4:]], **kwargs)
        processes.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    try:
        yield tmp_path, processes
    finally:
        runtime.stop(tmp_path, MODEL)
        for process in processes:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)


def test_one_launch_reuse_and_stop(worker):
    root, processes = worker
    barrier = Barrier(4)

    def call(i):
        barrier.wait(timeout=5)
        return send_query(root, MODEL, {"query": str(i)})

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(call, range(4)))
    assert len(processes) == 1
    assert (root / "warms").read_text().splitlines() == [str(processes[0].pid)]
    assert results == [{"pid": processes[0].pid, "query": str(i)} for i in range(4)]
    status = runtime.status(root, "sentence-transformers/" + MODEL)
    assert status["pid"] == processes[0].pid and status["searches"] == 4
    with pytest.raises(CoreV2Error, match="domain error"):
        send_query(root, MODEL, {"error": True})
    assert runtime.stop(root, MODEL)
    processes[0].wait(timeout=5)
    assert not runtime.status(root, MODEL)["running"]


def test_crash_recovery(worker):
    root, processes = worker
    runtime.start(root, MODEL)
    assert send_query(root, MODEL, {"query": "first"})
    processes[0].kill()
    processes[0].wait(timeout=5)
    assert send_query(root, MODEL, {"query": "second"})
    assert len(processes) == 2


def test_stop_during_startup(worker):
    root, processes = worker
    runtime.start(root, "slow")
    state = runtime.status(root, "slow")
    assert state["running"] and state["pid"] == processes[0].pid
    assert runtime.stop(root, "slow")
    processes[0].wait(timeout=5)


def test_unavailable_encoder_releases_lock(worker):
    root, processes = worker
    # A worker that cannot warm exits before binding the socket.
    runtime.start(root, "failed")
    processes[0].wait(timeout=5)
    assert not runtime.status(root, "failed")["running"]
    assert send_query(root, "failed", {"query": "q"}) is None
    assert len(processes) == 1
    assert not runtime.status(root, "failed")["running"]


def test_repaired_snapshot_bypasses_failed_generation(worker):
    root, processes = worker
    lock = runtime._endpoint(root, MODEL).path.with_suffix(".lock")
    runtime._private_dir(lock.parent)
    with lock.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(b"failed:previous-snapshot")
    assert send_query(root, MODEL, {"query": "ready"})
    assert len(processes) == 1


def test_untrusted_peer_and_cancelled_client(worker, monkeypatch):
    root, _ = worker
    assert send_query(root, MODEL, {"query": "first"})
    endpoint = runtime._endpoint(root, MODEL)
    with socket.socket(socket.AF_UNIX) as abandoned:
        runtime._connect(endpoint, abandoned)
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "same_user", lambda stream: False)
        assert send_query(root, MODEL, {"query": "private"}) is None
    assert runtime.status(root, MODEL)["searches"] == 1


def test_generation_mismatch_never_sends_query(worker, monkeypatch):
    root, _ = worker
    assert send_query(root, MODEL, {"query": "first"})
    from indexed.core import runtime_search

    monkeypatch.setattr(runtime_search, "identity", lambda model: "changed")
    assert send_query(root, MODEL, {"query": "private"}) is None
    assert runtime.status(root, MODEL)["searches"] == 1
    assert runtime.stop(root, MODEL)


def test_live_endpoint_survives_cleanup(worker):
    from indexed.core._runtime_worker import _remove_stale

    root, _ = worker
    assert send_query(root, MODEL, {"query": "first"})
    with pytest.raises(FileExistsError):
        _remove_stale(runtime._endpoint(root, MODEL).path)
    assert runtime.status(root, MODEL)["running"]


def test_restart_immediately_after_stop(worker):
    root, processes = worker
    assert send_query(root, MODEL, {"query": "first"})
    assert runtime.stop(root, MODEL)
    assert send_query(root, MODEL, {"query": "second"})
    assert len(processes) == 2


def test_busy_worker_falls_back_before_sending_query(worker):
    root, _ = worker
    assert send_query(root, MODEL, {"query": "first"})
    with socket.socket(socket.AF_UNIX) as stalled:
        runtime._connect(runtime._endpoint(root, MODEL), stalled)
        assert runtime.receive(stalled, 1)["protocol"] == 2
        assert send_query(root, MODEL, {"query": "busy"}) is None
    assert runtime.status(root, MODEL)["searches"] == 1


def test_model_change_replaces_worker(worker):
    root, processes = worker
    assert send_query(root, MODEL, {"query": "first"})
    assert not runtime.status(root, "other")["ready"]
    assert send_query(root, "other", {"query": "next"})
    processes[0].wait(timeout=5)
    assert len(processes) == 2
    assert runtime.status(root, "other")["pid"] == processes[1].pid
    assert runtime.stop(root, MODEL)
