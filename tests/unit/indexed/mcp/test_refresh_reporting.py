"""Status resources, ``inspect`` and ``remove`` and the refresh sidecar."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from indexed.cli.knowledge.commands import inspect as inspect_command
from indexed.core import refresh_state
from indexed.core.collection_models import CollectionInfo
from indexed.core.v2.sync import SyncState
from indexed.mcp import resources

NOW = datetime.now(timezone.utc)


def _collection(base: Path, name: str = "docs", *, synced: bool = True) -> None:
    (base / name).mkdir(parents=True)
    (base / name / "manifest.json").write_text(
        json.dumps(
            {
                "version": "2",
                "createdTime": "c1",
                "updatedTime": "2026-01-01T00:00:00+00:00",
                "reader": {"type": "jira"},
            }
        )
    )
    if synced:
        SyncState().save(base / name)


def _fail(base: Path) -> None:
    state = refresh_state.record_attempt(None, "c1", 3600, NOW)
    refresh_state.write_state(
        base, "docs", refresh_state.with_error(state, "401 from Jira")
    )


def _block(base: Path, interval: float | None, *, on: bool = True) -> dict[str, Any]:
    refresher = SimpleNamespace(interval_of=lambda *_: interval) if on else None
    return resources._refresh_block(refresher, base, "docs")


def test_off_without_opting_in(tmp_path: Path) -> None:
    _collection(tmp_path)

    assert _block(tmp_path, None, on=False) == {"state": "off"}


def test_on_with_the_effective_interval(tmp_path: Path) -> None:
    _collection(tmp_path)

    assert _block(tmp_path, 1800) == {"state": "on", "interval_seconds": 1800}
    assert _block(tmp_path, None) == {"state": "off"}


def test_says_why_it_cannot_refresh(tmp_path: Path) -> None:
    _collection(tmp_path, synced=False)

    block = _block(tmp_path, 1800)

    assert block["state"] == "not_incremental"
    assert "indexed index update docs" in block["reason"]


def test_shows_the_failure(tmp_path: Path) -> None:
    _collection(tmp_path)
    _fail(tmp_path)

    block = _block(tmp_path, 3600)

    assert block["error"] == "401 from Jira"
    assert block["consecutive_failures"] == 1
    assert block["next_attempt_at"] > NOW.isoformat()
    assert _block(tmp_path, None, on=False)["error"] == "401 from Jira"


def test_resource_entries_carry_the_block(
    tmp_path: Path, mcp_status: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _collection(tmp_path)
    scope = SimpleNamespace(
        collections_path=tmp_path,
        selection=SimpleNamespace(scope=("docs",)),
        intended_names=["docs"],
    )

    async def resolve(*_: Any, **__: Any) -> Any:
        return scope

    monkeypatch.setattr(resources, "resolve_request_scope", resolve)
    monkeypatch.setattr(resources, "require_in_scope", lambda *_: None)
    monkeypatch.setattr(resources, "svc_status", lambda *_, **__: [mcp_status("docs")])
    monkeypatch.setattr(resources, "scope_of", lambda *_: (("docs",), ()), raising=True)
    monkeypatch.setattr(
        resources, "declare_sources", lambda **_: [{"collection": "docs"}]
    )
    from fastmcp import FastMCP

    captured: dict[str, Any] = {}
    server = FastMCP("t")

    def register(uri: str, **_: Any) -> Any:
        return lambda function: captured.setdefault(uri, function)

    monkeypatch.setattr(server, "resource", register)
    resources.register_resources(
        server, lambda: SimpleNamespace(include_index_size=False)
    )

    listed = asyncio.run(captured["resource://collections/status"]())
    single = asyncio.run(captured["resource://collection/{name}"]("docs"))

    assert listed["collections"][0]["refresh"] == {"state": "off"}
    assert single["refresh"] == {"state": "off"}


def test_inspect_prints_the_failure() -> None:
    failure = {
        "consecutive_failures": 2,
        "last_attempt_at": "a",
        "next_attempt_at": "b",
        "error": "401 from Jira",
    }

    rows = dict(
        inspect_command._build_collection_rows(
            CollectionInfo(name="docs", refresh=failure), None
        )
    )

    assert rows["Refresh"] == "failed 2 times, next attempt b: 401 from Jira"


def test_inspect_json_has_refresh_only_after_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    printed: list[Any] = []
    monkeypatch.setattr(inspect_command, "print_json", printed.append)

    inspect_command.format_collections_json([CollectionInfo(name="docs")])
    inspect_command.format_collection_json(
        CollectionInfo(name="docs", refresh={"error": "x"})
    )

    assert "refresh" not in printed[0][0]
    assert printed[1]["refresh"] == {"error": "x"}
