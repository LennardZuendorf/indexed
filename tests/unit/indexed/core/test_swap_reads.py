"""No read fails or loses a source while a new index is swapped in (background-refresh/2).

``replace_dir`` is paused for real between its two renames, in a thread of this process
or in another process. Every read then starts during the pause, and also before it: the
swap begins at each point where the read holds no publication lock.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.composition import resolve_collections_context
from indexed.config import checkout_generations
from indexed.config.errors import ConfigurationError
from indexed.connectors.files.connector import FileSystemConnector
from indexed.core import engine, runtime, runtime_search, runtime_transport
from indexed.core.v2 import ingestion, services
from indexed.core.v2.persist import replace_dir
from indexed.lsp.backend import KnowledgeBackend
from indexed.mcp import scope as mcp_scope
from indexed.protocols import SourceConfig
from indexed.protocols.reference import (
    ResultReference,
    chunk_digest,
    encode_reference,
)
from indexed.utils import publish_lock
from tests.conftest import run_git
from tests.unit.indexed.core.test_recovery import dead_pid
from tests.unit.indexed.core.v2._engine_helpers import (
    make_connector_factory,
    make_doc,
    make_update_manifest_factory,
    mock_embedding,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(os.name != "posix", reason="Windows takes no lock"),
]
WAIT = 30.0  # only a deadlock ever reaches it
PAUSE = 0.15
MODEL = "all-MiniLM-L6-v2"

_CHILD = """
import os, sys
from pathlib import Path
from indexed.core.collection_guard import collection_guard
from indexed.core.v2.persist import replace_dir
rename = os.rename
def paused(source, target):
    rename(source, target)
    if ".trash-" in str(target):
        print("paused", flush=True)
        sys.stdin.readline()
os.rename = paused
dest = Path(sys.argv[1])
staging = dest.with_name(f"{dest.name}.tmp-{os.getpid()}-abcdef12")
rename(sys.argv[2], staging)
with collection_guard(dest):
    replace_dir(staging, dest)
"""


class Store:
    """A selected files collection with a git baseline, and a swap to pause."""

    def __init__(self, base: Path, source: Path, workspace: Path) -> None:
        self.base, self.source, self.workspace = base, source, workspace
        self.docs = base / "docs"
        self.path = str(base)

    def _next_generation(self) -> Path:
        built = self.base.parent / "built"
        shutil.copytree(self.docs, built)
        return built

    @contextmanager
    def paused(self, process: str) -> Iterator[Callable[[], None]]:
        """The state between the renames; calling the yielded value ends it."""
        built = self._next_generation()
        swap = self._in_child if process == "child" else self._in_thread
        with swap(built) as finish:
            assert not self.docs.exists()
            assert list(self.base.glob("docs.trash-*"))
            yield finish
        assert self.docs.is_dir()

    @contextmanager
    def _in_child(self, built: Path) -> Iterator[Callable[[], None]]:
        child = subprocess.Popen(
            [sys.executable, "-c", _CHILD, str(self.docs), str(built)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert child.stdin is not None and child.stdout is not None
        try:
            assert child.stdout.readline().strip() == "paused"
            yield child.stdin.close
            child.stdin.close()
            assert child.wait(timeout=WAIT) == 0
        finally:
            child.kill()
            child.wait(timeout=WAIT)

    @contextmanager
    def _in_thread(self, built: Path) -> Iterator[Callable[[], None]]:
        paused, resume, done = (threading.Event() for _ in range(3))
        rename = os.rename

        def pausing(source: Any, target: Any) -> None:
            rename(source, target)
            if ".trash-" in str(target):
                paused.set()
                assert resume.wait(WAIT)

        def swap() -> None:
            staging = self.base / f"docs.tmp-{os.getpid()}-abcdef12"
            rename(built, staging)
            with engine.collection_guard(self.docs):
                replace_dir(staging, self.docs)
            done.set()

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(os, "rename", pausing)
            threading.Thread(target=swap, daemon=True).start()
            assert paused.wait(WAIT)
            try:
                yield resume.set
            finally:
                resume.set()
            assert done.wait(WAIT)


@pytest.fixture
def store(
    tmp_path: Path, git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Store]:
    home = tmp_path / "home"
    base = home / ".indexed" / "data" / "collections"
    base.mkdir(parents=True)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "indexed.toml").write_text(
        'version = 1\n\n[collections]\nuse = ["docs"]\n'
    )
    source = git_repo / "source"
    source.mkdir()
    (source / "a.md").write_text("penguin")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "source")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(workspace)
    monkeypatch.setattr(mcp_scope, "_explicit_workspace", workspace)
    monkeypatch.setattr(runtime_transport, "request", _worker)
    monkeypatch.setattr(runtime_search, "_encoder", _encoder)
    with mock_embedding():
        ingestion.create(
            [_config("docs")],
            use_cache=False,
            collections_path=str(base),
            connector_factory=make_connector_factory(
                [make_doc("a.md", ["penguin"])],
                {"type": "localFiles", "basePath": str(source)},
            ),
        )
        FileSystemConnector(path=str(source)).save_state(str(base / "docs"))
        yield Store(base, source, workspace)


def _config(name: str) -> SourceConfig:
    return SourceConfig(name=name, type="localFiles", base_url_or_path="")


def _encoder(model: str) -> Any:
    from llama_index.core.embeddings import MockEmbedding

    return MockEmbedding(embed_dim=8, model_name=model)


def _in_time(call: Callable[[], Any]) -> Any:
    """Run ``call`` in a daemon thread, so a deadlock fails instead of hanging."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(WAIT)
    assert not thread.is_alive(), "the call deadlocked"
    if "error" in box:
        raise box["error"]
    return box["value"]


_requests: list[str] = []


def _worker(root: Path, model: str, payload: Any, descriptors: list[int]) -> Any:
    """The shared worker: another thread, which owns none of the caller's locks."""
    assert not publish_lock.holds_publication_lock(), "the caller must release first"
    _requests.append(model)
    return _in_time(lambda: runtime_search.execute(root, model, payload, descriptors))


# ── the reads ────────────────────────────────────────────────────────────────


def _fresh(verdict: Any) -> None:
    assert verdict is not None and verdict["status"] == "fresh", verdict


def _status(names: list[str] | None) -> Callable[[Store], None]:
    def call(store: Store) -> None:
        rows = engine.status(names, collections_path=store.path, include_freshness=True)
        assert [row.name for row in rows] == ["docs"]
        assert rows[0].disk_size_bytes
        _fresh(rows[0].freshness)

    return call


def _search(names: list[str] | None, shared: bool) -> Callable[[Store], None]:
    def call(store: Store) -> None:
        _requests.clear()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(runtime, "runtime_model", lambda: MODEL)
            result = engine.search(
                "penguin",
                configs=None if names is None else [_config(name) for name in names],
                collections_path=store.path,
                include_freshness=True,
                shared=shared,
            )
        assert bool(_requests) is shared  # a swap must not make the client skip it
        assert list(result) == ["docs"]
        assert result["docs"]["results"], result
        _fresh(result["docs"]["freshness"])

    return call


def _payload_is_whole(payload: dict[str, Any]) -> None:
    (source,) = payload["sources"]
    assert source["collection"] == "docs" and source["status"] == "ok", payload
    assert source["refreshed_at"]
    assert payload["documents"] and not payload["collection_errors"]


def _mcp_search(store: Store) -> None:
    from indexed.mcp.server import mcp

    async def call() -> Any:
        tool: Any = await mcp.get_tool("search")
        return await tool.fn(query="penguin", min_relevance=0, include_freshness=True)

    payload = asyncio.run(call())
    _payload_is_whole(payload)
    assert "fresh" in json.dumps(payload)


def _mcp_resource(store: Store) -> None:
    from indexed.mcp.server import mcp

    async def call() -> Any:
        resource: Any = await mcp.get_resource("resource://collections/status")
        return await resource.fn()

    payload = asyncio.run(call())
    assert [row["name"] for row in payload["collections"]] == ["docs"]
    assert "status" not in payload["sources"][0]
    _fresh(payload["collections"][0]["freshness"])


def _selection(store: Store) -> None:
    selection = resolve_collections_context(strict_selection=True).selection
    assert selection is not None
    assert selection.names == ("docs",) and not selection.unresolved


def _cli_search(*options: str) -> Callable[[Store], None]:
    def call(store: Store) -> None:
        arguments = ["--simple-output", "index", "search", "penguin", *options]
        result = CliRunner().invoke(app, arguments)
        assert result.exit_code == 0, result.output
        _payload_is_whole(json.loads(result.stdout))

    return call


def _inspect(names: list[str] | None) -> Callable[[Store], None]:
    def call(store: Store) -> None:
        (row,) = engine.inspect(names, collections_path=store.path)
        assert row.name == "docs" and row.source_path == str(store.source)
        assert row.disk_size_bytes
        _fresh(row.freshness)
        (engine_row,) = engine.engine_descriptors(names, collections_path=store.path)
        assert engine_row.embedding_model

    return call


def _expand(store: Store) -> None:
    reference = encode_reference(
        ResultReference("docs", "a.md", 0, chunk_digest("penguin"))
    )
    window = engine.expand(reference, collections_path=store.path)
    assert "penguin" in json.dumps(window)


def _lsp(store: Store) -> None:
    backend = KnowledgeBackend(store.path, workspace=store.workspace)
    file = str(store.source / "a.md")
    assert backend.indexed_digest("docs", file)
    owner = backend.collection_for_path(file)
    assert owner is not None and owner.name == "docs"
    assert backend.search("penguin", "docs")["docs"]["results"]


def _services(store: Store) -> None:
    """The engine internals list collections for themselves."""
    (row,) = services.status(collections_path=store.path)
    (info,) = services.inspect(collections_path=store.path)
    assert row["name"] == info["name"] == "docs"
    assert services.search("penguin", collections_path=store.path)["docs"]["results"]


def _write_checks(store: Store) -> None:
    """What ``create``, ``update``, ``remove`` and ``watch`` read before they write."""
    from indexed.cli.knowledge.commands import update_service

    engine.preflight_create("docs", store.path)
    engine.require_live_source("docs", store.path)
    assert engine.collection_exists("docs", store.path)
    reader = update_service._read_manifest_reader_config("docs", store.path)
    assert reader["basePath"] == str(store.source)


def _init_compare(store: Store) -> None:
    """``indexed init`` must not take a collection in a swap for a free name."""
    reader = engine.source_reader("docs", store.path)
    assert reader is not None and reader["basePath"] == str(store.source)
    checkout = engine.checkout_source("docs", store.path, workspace=store.workspace)
    assert checkout is None


READS: dict[str, Callable[[Store], None]] = {
    "status-named": _status(["docs"]),
    "status-unnamed": _status(None),
    "search-named": _search(["docs"], shared=False),
    "search-unnamed": _search(None, shared=False),
    "search-named-shared": _search(["docs"], shared=True),
    "search-unnamed-shared": _search(None, shared=True),
    "mcp-search": _mcp_search,
    "mcp-status": _mcp_resource,
    "cli-selection": _selection,
    "cli-search": _cli_search(),
    "cli-search-named": _cli_search("--collection", "docs"),
    "cli-changed-since": _cli_search("--changed-since", "HEAD~1"),
    "inspect-named": _inspect(["docs"]),
    "inspect-unnamed": _inspect(None),
    "expand": _expand,
    "lsp": _lsp,
    "cli-changed-since-named": _cli_search(
        "--changed-since", "HEAD~1", "--collection", "docs"
    ),
    "services": _services,
    "write-checks": _write_checks,
    "init-compare": _init_compare,
}


@pytest.mark.parametrize("process", ["child", "thread"])
@pytest.mark.parametrize("name", READS)
def test_a_read_started_during_the_swap_waits(
    store: Store, name: str, process: str
) -> None:
    with store.paused(process) as finish:
        timer = threading.Timer(PAUSE, finish)
        timer.start()
        _in_time(lambda: READS[name](store))
        timer.join()


def _foreign_read(store: Store) -> None:
    """Another repository asks whether it may only read ``docs``, and which build."""
    assert checkout_generations.reads_foreign(store.workspace, store.docs)
    (row,) = checkout_generations.inspect_checkouts(store.workspace, store.docs)
    assert row["status"] == "read-only"


@pytest.mark.parametrize("process", ["child", "thread"])
def test_a_foreign_read_during_the_swap_waits(store: Store, process: str) -> None:
    index = store.docs / ".checkout-index"
    generation = "0" * 32
    built = checkout_generations.generation_directory(store.docs, generation)
    built.mkdir(parents=True)
    shutil.copy(store.docs / "manifest.json", built)
    row = {"repository": "owner", "worktree": "w", "ref": "r", "head": "h"}
    row |= {"generation": generation, "root": str(store.source), "pending": False}
    (index / "bindings.json").write_text(
        json.dumps(
            {"source": "source", "repository": "owner", "remote": ""}
            | {"bindings": {"key": row}, "retired": []}
        )
    )
    with store.paused(process) as finish:
        timer = threading.Timer(PAUSE, finish)
        timer.start()
        _in_time(lambda: _foreign_read(store))
        timer.join()


@pytest.mark.parametrize("name", READS)
def test_a_read_overtaken_by_the_swap_waits(store: Store, name: str) -> None:
    assert _overtake(store, READS[name]) > 0, "the read takes no publication lock"


def _overtake(store: Store, read: Callable[[Store], Any]) -> int:
    """Begin a swap after the read's first hold, then after its second, and so on."""
    take, release = publish_lock._take_shared, publish_lock._release
    point = 0
    while True:
        point += 1
        held: set[int] = set()
        released: list[int] = []
        swaps: list[Any] = []

        def taking(path: Path) -> int | None:
            fd = take(path)
            if fd is not None and path.name == "docs" and not swaps:
                held.add(fd)
            return fd

        def releasing(fd: int | None) -> None:
            release(fd)
            if fd not in held:
                return
            held.discard(fd)
            released.append(fd)
            if len(released) == point:
                swap = store.paused("thread")
                swaps.append(swap)
                threading.Timer(PAUSE, swap.__enter__()).start()

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(publish_lock, "_take_shared", taking)
            patch.setattr(publish_lock, "_release", releasing)
            try:
                _in_time(lambda: read(store))
            finally:
                for swap in swaps:
                    swap.__exit__(None, None, None)
        if not swaps:
            return point - 1


# ── recovery beside a lock ───────────────────────────────────────────────────


def test_reader_does_not_wait_on_guard(store: Store) -> None:
    """A dead writer's leftovers must not make a reader wait for a live writer."""
    leftover = store.base / f"docs.tmp-{dead_pid()}-abcdef12"
    shutil.copytree(store.docs, leftover)
    code = (
        "import sys; from pathlib import Path;"
        "from indexed.core.collection_guard import collection_guard\n"
        "from indexed.core.v2.persist import replace_dir\n"
        "import os, shutil\n"
        "dest = Path(sys.argv[1])\n"
        "with collection_guard(dest):\n"
        "    print('held', flush=True); sys.stdin.readline()\n"
        "    staging = dest.with_name(f'docs.tmp-{os.getpid()}-abcdef12')\n"
        "    shutil.copytree(dest, staging); replace_dir(staging, dest)\n"
        "    print('swapped', flush=True); sys.stdin.readline()\n"
    )
    writer = subprocess.Popen(
        [sys.executable, "-c", code, str(store.docs)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert writer.stdin is not None and writer.stdout is not None
    try:
        assert writer.stdout.readline().strip() == "held"
        for names in (["docs"], None):
            start = time.monotonic()
            _in_time(lambda: _status(names)(store))
            assert time.monotonic() - start < 5
        assert leftover.is_dir()  # skipped, not swept behind the writer's back
        writer.stdin.write("\n")
        writer.stdin.flush()
        assert _in_time(writer.stdout.readline).strip() == "swapped"
        _status(["docs"])(store)
    finally:
        writer.kill()
        writer.wait(timeout=WAIT)
    _status(["docs"])(store)
    assert not leftover.exists()


def _killed_between_renames(store: Store) -> None:
    pid = dead_pid()
    shutil.copytree(store.docs, store.base / f"docs.tmp-{pid}-abcdef12")
    store.docs.rename(store.base / f"docs.trash-{pid}")


@pytest.mark.parametrize(
    "name",
    [
        name
        for name in READS
        if name not in ("expand", "lsp", "write-checks", "init-compare")
    ],
)
def test_kill_between_renames_recovers_on_next_search(store: Store, name: str) -> None:
    _killed_between_renames(store)
    _in_time(lambda: READS[name](store))
    if name != "cli-selection":
        assert store.docs.is_dir()


def test_a_reader_waits_for_another_process_to_recover(store: Store) -> None:
    """Missing directory and busy guard: someone is about to put it back."""
    _killed_between_renames(store)
    busy, resume = threading.Event(), threading.Event()

    def recover() -> None:
        with engine.collection_guard(store.docs):
            busy.set()
            assert resume.wait(WAIT)
            engine._recover(store.base, ["docs"])

    thread = threading.Thread(target=recover, daemon=True)
    thread.start()
    assert busy.wait(WAIT)
    threading.Timer(PAUSE, resume.set).start()
    _in_time(lambda: _status(["docs"])(store))
    thread.join(WAIT)


def test_a_removal_during_the_swap_removes_the_collection(store: Store) -> None:
    with store.paused("child") as finish:
        threading.Timer(PAUSE, finish).start()
        _in_time(lambda: engine.clear(["docs"], store.path))
        assert not store.docs.exists()
        store.docs.mkdir()  # ``paused`` checks that the swap ended


def test_a_new_checkout_collection_does_not_take_a_swapped_name(store: Store) -> None:
    staged = store.base / ".checkout-new" / "docs"
    staged.mkdir(parents=True)
    with store.paused("child") as finish:
        threading.Timer(PAUSE, finish).start()
        with pytest.raises(ConfigurationError, match="created by another process"):
            _in_time(lambda: engine.publish_new(staged, store.docs))
    _status(["docs"])(store)


# ── what else a reader may find ──────────────────────────────────────────────


def test_leftovers_of_older_incidents_do_not_hide_a_swapped_collection(
    store: Store,
) -> None:
    """Both are ignored while the collection is in place, so also during a swap."""
    kept = store.base / ".recovery" / "docs"
    kept.mkdir(parents=True)
    marker = {"collection": "docs", "reason": "old", "preserved": ["docs.tmp-1-ab"]}
    (kept / "quarantine.json").write_text(json.dumps(marker))
    (store.base / "docs.v1-backup").mkdir()

    for read in (
        _status(["docs"]),
        _search(None, shared=False),
        _expand,
        lambda _: engine.require_live_source("docs", store.path),
    ):
        with store.paused("child") as finish:
            threading.Timer(PAUSE, finish).start()
            _in_time(lambda: read(store))
        assert _overtake(store, read) > 0


def test_an_update_keeps_a_baseline_until_it_writes_the_new_one(store: Store) -> None:
    (store.source / "a.md").write_text("walrus")
    verdicts: list[Any] = []

    def post_run() -> None:
        (row,) = engine.status(
            ["docs"], collections_path=store.path, include_freshness=True
        )
        verdicts.append(row.freshness)

    ingestion.update(
        [_config("docs")],
        collections_path=store.path,
        manifest_factory=make_update_manifest_factory(
            [make_doc("a.md", ["walrus"])], post_run=post_run
        ),
    )

    (verdict,) = verdicts
    assert verdict["status"] == "stale", verdict


def test_a_rebuild_publishes_its_baseline_with_the_index(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    (store.source / "a.md").write_text("walrus")
    fake = make_connector_factory(
        [make_doc("a.md", ["walrus"])],
        {"type": "localFiles", "basePath": str(store.source)},
    )(None)
    files = FileSystemConnector(path=str(store.source))
    monkeypatch.setattr(fake, "save_state", files.save_state, raising=False)
    renamed: list[bool] = []
    rename = os.rename

    def check(source: Any, target: Any) -> None:
        if Path(target) == store.docs:
            renamed.append((Path(source) / "state.json").is_file())
        rename(source, target)

    monkeypatch.setattr(os, "rename", check)
    ingestion.create(
        [_config("docs")],
        use_cache=False,
        collections_path=store.path,
        connector_factory=lambda cfg: fake,
    )

    assert renamed == [True]
    _status(["docs"])(store)


def test_a_removal_waits_for_a_read(store: Store) -> None:
    done = threading.Event()

    def remove() -> None:
        engine.clear(["docs"], store.path)
        done.set()

    with publish_lock.reading(store.docs):
        threading.Thread(target=remove, daemon=True).start()
        assert not done.wait(PAUSE)
        assert (store.docs / "storage" / "docstore.json").is_file()
    assert done.wait(WAIT)
    assert not store.docs.exists()


@pytest.mark.parametrize("name", READS)
def test_a_read_by_another_user_creates_nothing_in_the_store(
    store: Store, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.rmtree(store.base / publish_lock.LOCK_DIRECTORY)
    before = sorted(store.base.rglob("*"))
    other = os.geteuid() + 1
    monkeypatch.setattr(os, "geteuid", lambda: other)

    _in_time(lambda: READS[name](store))

    assert sorted(store.base.rglob("*")) == before
