"""Minimal system test for CLI help command."""

import webbrowser
import pytest
from click import unstyle
from typer.testing import CliRunner
from indexed.cli.app import app


@pytest.mark.benchmark(min_rounds=3, max_time=1.0)
def test_cli_help(benchmark):
    runner = CliRunner()

    def run_help():
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        stdout = unstyle(result.stdout)
        for label in (
            "--help",
            "--log-level",
            "Setup",
            "install --help",
            "Collections",
            "index search",
            "Configuration and storage",
            "config get",
            "Agent interfaces",
            "mcp inspect",
            "Resources",
            "docs",
            "license",
        ):
            assert label in stdout

    # Run performance benchmark on the CLI help invocation (includes all assertions)
    benchmark(run_help)

    hosts = runner.invoke(app, ["install", "--help"])
    assert hosts.exit_code == 0
    assert "claude-code" in unstyle(hosts.stdout)
    assert "codex" in unstyle(hosts.stdout)


@pytest.mark.benchmark(min_rounds=3, max_time=1.0)
def test_cli_license(benchmark):
    runner = CliRunner()

    def run_license():
        result = runner.invoke(app, ["license"])
        assert result.exit_code == 0
        stdout = result.stdout.lower()
        assert "indexed license" in stdout
        assert "sustainable use license" in stdout
        assert "acceptance" in stdout
        assert "copyright license" in stdout
        assert "limitations" in stdout
        assert "licensor" in stdout

    # Run performance benchmark on the CLI license invocation (includes all assertions)
    benchmark(run_license)


@pytest.mark.benchmark(min_rounds=3, max_time=1.0)
def test_cli_docs(benchmark, monkeypatch):
    runner = CliRunner()

    # Mock webbrowser.open to prevent actually opening a browser
    def fake_open(url):
        return True

    monkeypatch.setattr(webbrowser, "open", fake_open)

    def run_docs():
        result = runner.invoke(app, ["docs"])
        assert result.exit_code == 0
        stdout = result.stdout.lower()
        assert "opening" in stdout
        assert "documentation" in stdout
        assert "https://indexed.ignitr.dev/docs" in stdout

    # Run performance benchmark on the CLI docs invocation (includes all assertions)
    benchmark(run_docs)
