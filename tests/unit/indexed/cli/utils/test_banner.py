"""The CLI banner's visibility contract and its colour-free rendering.

Indexed v10 shows the INDEXED art only for a bare ``indexed`` and the first
``indexed init``: never off a TTY, in CI, with machine output, or under 72
columns. The art is terminal furniture, so it must carry no colour at all —
cobalt in particular is graphics-only.
"""

from __future__ import annotations

import io
from typing import cast, TextIO

import pytest
from rich.console import Console

from indexed.cli.utils import banner as banner_mod

pytestmark = pytest.mark.unit


class _Tty(io.StringIO):
    """A stream that claims to be a terminal."""

    def isatty(self) -> bool:
        return True


def _stream(tty: bool) -> TextIO:
    return cast(TextIO, _Tty() if tty else io.StringIO())


def test_banner_shows_on_a_wide_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv(banner_mod.NO_BANNER_ENV, raising=False)

    assert banner_mod.banner_enabled(argv=["indexed"], stream=_stream(True), width=100)


def test_banner_is_silent_when_piped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)

    assert not banner_mod.banner_enabled(
        argv=["indexed"], stream=_stream(False), width=100
    )


def test_banner_is_silent_with_machine_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CI", raising=False)

    assert not banner_mod.banner_enabled(
        argv=["indexed", "index", "search", "q", "--json"],
        stream=_stream(True),
        width=100,
    )
    assert not banner_mod.banner_enabled(
        argv=["indexed", "--simple-output"], stream=_stream(True), width=100
    )


def test_banner_is_silent_in_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")

    assert not banner_mod.banner_enabled(
        argv=["indexed"], stream=_stream(True), width=100
    )
    monkeypatch.setenv("CI", "false")
    assert banner_mod.banner_enabled(argv=["indexed"], stream=_stream(True), width=100)


@pytest.mark.parametrize("width, expected", [(71, False), (72, True), (120, True)])
def test_banner_needs_72_columns(
    monkeypatch: pytest.MonkeyPatch, width: int, expected: bool
) -> None:
    monkeypatch.delenv("CI", raising=False)

    assert (
        banner_mod.banner_enabled(argv=["indexed"], stream=_stream(True), width=width)
        is expected
    )


def test_rendered_banner_has_no_colour(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plain foreground: no gradient, no cobalt, no ANSI colour at all."""
    monkeypatch.setattr(banner_mod, "banner_enabled", lambda: True)
    sink = io.StringIO()
    console = Console(file=sink, force_terminal=False, width=200, color_system=None)

    assert banner_mod.print_indexed_banner(console=console) is True

    rendered = sink.getvalue()
    assert "█" in rendered
    assert "\x1b[" not in rendered
    assert "#2340FF" not in rendered
    assert "#2581C4" not in rendered


def test_print_is_a_noop_when_the_stream_is_not_a_tty(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("CI", raising=False)

    assert banner_mod.print_indexed_banner() is False
    assert capsys.readouterr().err == ""
