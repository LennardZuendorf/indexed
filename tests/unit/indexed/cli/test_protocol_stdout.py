"""``lsp`` and ``mcp run``: stdout is the protocol, so errors go to stderr."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from indexed.cli.app import main
from indexed.cli.utils.console import console
from indexed.config.errors import StorageError


@pytest.fixture(autouse=True)
def _workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    # Restored afterwards: the console is shared by the whole test process.
    monkeypatch.setattr(console, "stderr", False)


def run_main(monkeypatch: pytest.MonkeyPatch, capsys, *args: str):
    monkeypatch.setattr(sys, "argv", ["indexed", *args])
    with pytest.raises(SystemExit) as excinfo:
        main()
    output = capsys.readouterr()
    return excinfo.value.code, output.out, output.err


@pytest.mark.parametrize(
    ("args", "code", "reason"),
    [
        (("--engine", "v7", "lsp"), 2, "Invalid engine"),
        (("--local", "lsp"), 3, "unsupported version 9"),
        (("--simple-output", "lsp"), 3, "unsupported version 9"),
        (("lsp", "--bogus"), 2, "No such option"),
        (("--bogus", "lsp"), 2, "No such option"),
        (("--engine", "v7", "mcp", "run"), 2, "Invalid engine"),
        (("--engine", "v7", "mcp run"), 2, "Invalid engine"),
        (("--engine", "v7", "mcp"), 2, "Invalid engine"),
        (("--engine", "v7", "mcp", "-w", "inspect"), 2, "Invalid engine"),
        (("--engine", "v7", "mcp", "-w", "x", "run"), 2, "Invalid engine"),
        (("mcp", "run", "--transport", "x"), 2, "Invalid transport"),
    ],
)
def test_a_start_up_error_goes_to_stderr(
    tmp_path: Path, monkeypatch, capsys, args, code, reason
) -> None:
    (tmp_path / "indexed.toml").write_text("version = 9\n")

    exit_code, out, err = run_main(monkeypatch, capsys, *args)

    assert (exit_code, out) == (code, "")
    assert reason in " ".join(err.split())


@pytest.mark.parametrize(
    ("target", "args"),
    [
        ("indexed.lsp.server.serve", ("lsp",)),
        ("indexed.mcp.server.mcp.run", ("mcp", "run")),
    ],
)
def test_an_error_while_serving_goes_to_stderr(
    monkeypatch, capsys, target, args
) -> None:
    def broken(*_args: object, **_kwargs: object) -> int:
        raise StorageError("store went away")

    monkeypatch.setattr(target, broken)

    code, out, err = run_main(monkeypatch, capsys, *args)

    assert (code, out) == (3, "")
    assert "store went away" in err


def test_an_unexpected_exception_goes_to_stderr() -> None:
    script = (
        "import sys, indexed.lsp.server as server\n"
        "from indexed.cli.app import main\n"
        "def broken(backend): raise RuntimeError('kaboom')\n"
        "server.serve = broken\n"
        "sys.argv = ['indexed', 'lsp']\n"
        "main()\n"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True)

    assert (result.returncode, result.stdout) == (1, b"")
    assert b"kaboom" in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        ("search", "lsp"),
        ("mcp", "inspect"),
        ("mcp", "-w", "run", "inspect"),
        ("mcp inspect",),
        ("mcp", "dev"),
        ("mcp", "docs"),
    ],
)
def test_other_commands_still_report_on_stdout(monkeypatch, capsys, command) -> None:
    code, out, err = run_main(monkeypatch, capsys, "--engine", "v7", *command)

    assert code == 2
    assert "Invalid engine" in out
    assert "Invalid engine" not in err
