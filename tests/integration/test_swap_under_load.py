"""Searches keep answering while another process publishes new indexes (background-refresh/2)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.cli.composition import resolve_collections_context
from indexed.config import reload as reload_config
from indexed.core import engine
from tests.conftest import model_available, run_git

UPDATES = 20
WAIT = 300.0
# Checked at import: the session fixture sandboxes HOME before any test runs.
_MODEL_CACHED = model_available()

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Windows takes no lock")

_UPDATER = """
import sys
from pathlib import Path
from typer.testing import CliRunner
from indexed.cli.app import app
source, collection = map(Path, sys.argv[1:3])
swaps = 0
for number in range(int(sys.argv[3])):
    before = collection.stat().st_ino
    (source / "log.md").write_text(f"# Log\\n\\npenguin survey, revision {number}\\n")
    done = CliRunner().invoke(app, ["index", "update", "docs"])
    assert done.exit_code == 0, done.output
    swaps += collection.stat().st_ino != before
print(f"swaps={swaps}")
"""


@pytest.fixture(autouse=True)
def _live_model() -> None:
    if _MODEL_CACHED:
        return
    reason = "Embedding model not cached (requires all-MiniLM-L6-v2)"
    if os.environ.get("INDEXED_REQUIRE_LIVE_MODEL") == "1":
        pytest.fail(f"{reason}; INDEXED_REQUIRE_LIVE_MODEL=1 forbids the skip")
    pytest.skip(reason)


@pytest.mark.parametrize("shared", [False, True], ids=["local", "shared-worker"])
def test_searches_survive_updates_from_another_process(
    git_repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    shared: bool,
) -> None:
    source = git_repo / "source"
    source.mkdir()
    (source / "log.md").write_text("# Log\n\npenguin survey, revision none\n")
    (source / "notes.md").write_text("# Notes\n\nField logistics and staffing.\n")
    run_git(git_repo, "add", ".")
    run_git(git_repo, "commit", "-m", "source")
    # Outside the source's repository: a checkout-managed collection is never swapped.
    workspace = tmp_path_factory.mktemp("workspace")
    (workspace / "indexed.toml").write_text(
        'version = 1\n\n[collections]\nuse = ["docs"]\n'
    )
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("INDEXED__RUNTIME__ENABLED", str(shared).lower())
    reload_config()
    created = CliRunner().invoke(
        app, ["create", "files", "--path", str(source), "--collection", "docs"]
    )
    assert created.exit_code == 0, created.output
    base = isolated_home / ".indexed" / "data" / "collections"

    def search() -> str:
        selection = resolve_collections_context(strict_selection=True).selection
        assert selection is not None and selection.names == ("docs",)
        (row,) = engine.status(["docs"], collections_path=str(base))
        assert row.number_of_documents == 2
        result = engine.search(
            "penguin survey revision",
            collections_path=str(base),
            shared=shared,
            include_matched_chunks=True,
            include_freshness=True,
        )
        assert list(result) == ["docs"] and "error" not in result["docs"], result
        assert result["docs"]["results"], result
        assert result["docs"]["freshness"]["status"] in ("fresh", "stale"), result
        return str(result["docs"]["results"])

    stop = threading.Event()
    failures: list[BaseException] = []
    searches: list[int] = []

    def search_for_ever() -> None:
        count = 0
        try:
            while not stop.is_set():
                search()
                count += 1
        except BaseException as exc:
            failures.append(exc)
        searches.append(count)

    try:
        search()  # imports, and the worker's start, before the threads
        threads = [
            threading.Thread(target=search_for_ever, daemon=True) for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        try:
            updater = subprocess.run(
                [sys.executable, "-c", _UPDATER, source, base / "docs", str(UPDATES)],
                capture_output=True,
                text=True,
                timeout=WAIT,
            )
        finally:
            stop.set()
            for thread in threads:
                thread.join(60)
        assert not any(thread.is_alive() for thread in threads), "a search hangs"
        assert not failures, failures[0]
        assert updater.returncode == 0, updater.stdout + updater.stderr
        assert f"swaps={UPDATES}" in updater.stdout
        assert min(searches) >= UPDATES // 2, searches
        assert f"revision {UPDATES - 1}" in search()
        if shared:
            assert engine.runtime_status(str(base))["searches"] > 0
    finally:
        engine.stop_runtime(str(base))
