"""Benchmarks for the public and compatibility search help entry points."""

import pytest
from typer.testing import CliRunner

from indexed.cli.app import app


@pytest.mark.benchmark(min_rounds=3, max_time=1.0)
def test_cli_search_help(benchmark):
    """Benchmark: `indexed search --help` startup time.

    This measures the cost of importing the search command module and
    rendering help — WITHOUT loading any ML models. Should be <500ms.
    """
    runner = CliRunner()

    def run_search_help():
        result = runner.invoke(app, ["search", "--help"])
        assert result.exit_code == 0
        stdout = result.stdout.lower()
        assert "search" in stdout
        assert "query" in stdout

    benchmark(run_search_help)


@pytest.mark.benchmark(min_rounds=3, max_time=1.0)
def test_cli_index_search_help(benchmark):
    """Benchmark: `indexed index search --help` startup time.

    Tests the public (non-hidden) search command path.
    """
    runner = CliRunner()

    def run_index_search_help():
        result = runner.invoke(app, ["index", "search", "--help"])
        assert result.exit_code == 0
        stdout = result.stdout.lower()
        assert "search" in stdout
        assert "query" in stdout

    benchmark(run_index_search_help)
