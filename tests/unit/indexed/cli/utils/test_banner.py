"""The banner gate: decoration only where a human is watching.

The wordmark is the only thing here with no payload value, so it must never
reach a pipe, a machine payload, CI, or a terminal too narrow to hold the art.
"""

from unittest.mock import patch

import pytest

from indexed.cli.utils import banner


class _FakeConsole:
    def __init__(self, is_terminal: bool, width: int) -> None:
        self.is_terminal = is_terminal
        self.width = width


@pytest.fixture(autouse=True)
def _no_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a real CI variable on the host out of every case."""
    monkeypatch.delenv("CI", raising=False)


@pytest.mark.parametrize(
    ("is_terminal", "width", "expected"),
    [
        (True, 120, True),
        (True, banner.MIN_BANNER_WIDTH, True),
        (True, banner.MIN_BANNER_WIDTH - 1, False),
        (False, 120, False),
    ],
)
def test_banner_needs_a_wide_terminal(
    is_terminal: bool, width: int, expected: bool
) -> None:
    with patch.object(banner, "Console", return_value=_FakeConsole(is_terminal, width)):
        assert banner.should_print_banner() is expected


def test_banner_is_suppressed_in_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    with patch.object(banner, "Console", return_value=_FakeConsole(True, 120)):
        assert banner.should_print_banner() is False


def test_banner_is_suppressed_for_machine_output() -> None:
    with patch.object(banner, "Console", return_value=_FakeConsole(True, 120)):
        assert banner.should_print_banner(json_mode=True) is False


def test_banner_is_suppressed_with_json_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        banner.sys, "argv", ["indexed", "index", "search", "q", "--json"]
    )
    with patch.object(banner, "Console", return_value=_FakeConsole(True, 120)):
        assert banner.should_print_banner() is False


def test_banner_is_stderr_only_and_carries_no_colour(
    capsys: pytest.CaptureFixture,
) -> None:
    """Cobalt is graphics-only: the art must emit no ANSI SGR sequence at all."""
    banner.print_indexed_banner()
    captured = capsys.readouterr()

    assert "█" in captured.err
    assert "\x1b[" not in captured.err
    assert captured.out == ""
