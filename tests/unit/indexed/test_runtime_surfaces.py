"""Shared search wiring at app entry points."""

import asyncio
import json
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app
from indexed.core import engine


@pytest.fixture
def start(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with patch.object(engine, "start_runtime") as start_runtime:
        yield start_runtime


@pytest.mark.parametrize("args", [["--help"], ["--version"], ["runtime", "--help"]])
def test_help_and_version_do_not_warm_the_worker(start, args):
    assert CliRunner().invoke(app, args).exit_code == 0
    start.assert_not_called()


def test_init_starts_only_after_model_setup(start, monkeypatch):
    monkeypatch.setenv("INDEXED__CORE__V2__EMBEDDING__MODEL_NAME", "custom")
    with (
        patch("indexed.core.model_cache.is_model_cached", return_value=False),
        patch("indexed.core.model_cache.ensure_model") as download,
        patch(
            "indexed.core.model_cache.get_cache_info",
            return_value={"cache_dir": "", "models": []},
        ),
    ):
        result = CliRunner().invoke(app, ["init", "--skip-model"])
        assert result.exit_code == 0
        start.assert_not_called()
        download.side_effect = lambda *args, **kwargs: start.assert_not_called()
        result = CliRunner().invoke(app, ["init"])
        assert result.exit_code == 0
        download.assert_called_once_with("custom", force=False)
        start.assert_called_once()
        assert start.call_args.kwargs["model"] == "custom"


def test_lsp_starts_runtime_before_serving(start):
    def serve(backend, **_):
        start.assert_called_once_with(backend.collections_path)
        backend.search("term")
        return 0

    with (
        patch("indexed.lsp.server.serve", serve),
        patch.object(engine, "search", return_value={}) as search,
    ):
        result = CliRunner().invoke(app, ["lsp"])
    assert result.exit_code == 0
    assert not result.stdout
    assert search.call_args.kwargs["shared"] is True


def test_runtime_commands_manage_without_starting(start):
    from indexed.config import get_collections_path, get_global_root

    path = str(get_collections_path(get_global_root()))
    status = {"running": True, "pid": 42, "searches": 3, "ready": True}
    with (
        patch.object(engine, "runtime_status", return_value=status) as query,
        patch.object(engine, "stop_runtime", return_value=True) as stop,
    ):
        result = CliRunner().invoke(app, ["runtime", "status", "--json"])
        assert result.exit_code == 0
        assert json.loads(result.stdout) == status
        query.assert_called_once_with(path)
        assert CliRunner().invoke(app, ["runtime", "stop"]).exit_code == 0
        stop.assert_called_once_with(path)
    start.assert_not_called()


def test_mcp_starts_for_global_store_before_serving(start):
    from indexed.config import get_collections_path, get_global_root
    from indexed.mcp.server import lifespan

    async def serve():
        async with lifespan(Mock()):
            start.assert_called_once_with(str(get_collections_path(get_global_root())))

    asyncio.run(serve())


def test_cli_default_search_uses_runtime():
    from indexed.cli.knowledge.commands import search as command

    with patch.object(engine, "search", return_value={}) as search:
        command.svc_search("term")
    search.assert_called_once_with("term", shared=True)
