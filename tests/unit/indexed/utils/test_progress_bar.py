"""Tests for the human phase display."""

from io import StringIO

import pytest
from rich.console import Console

from indexed.cli.utils import progress_bar
from indexed.utils import bootstrap_logging, emit_status


class _Terminal(StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize("ci,terminal", [(False, False), (True, True)])
def test_static_progress_emits_one_start_and_one_measured_finish(
    monkeypatch, ci, terminal
):
    output = StringIO()
    target = Console(file=output, force_terminal=terminal, color_system=None)
    monkeypatch.setattr(progress_bar, "console", target)
    monkeypatch.delenv("CI", raising=False)
    if ci:
        monkeypatch.setenv("CI", "true")

    with progress_bar.create_phased_progress() as progress:
        progress.start_phase("Generating Embeddings")
        progress.start_phase("Generating Embeddings", total=256)
        progress.advance("Generating Embeddings", 160)
        progress.finish_phase("Generating Embeddings")

    text = output.getvalue()
    assert text.count("Generating Embeddings") == 2
    assert text.count("160 / 256 chunks") == 1
    assert "256 / 256" not in text
    assert "\x1b[" not in text


def test_interactive_frame_moves_from_spinner_to_one_measured_bar(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    output = _Terminal()
    target = Console(file=output, force_terminal=True, color_system=None)
    monkeypatch.setattr(progress_bar, "console", target)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(progress_bar.time, "monotonic", lambda: 10.0)

    progress = progress_bar.create_phased_progress()
    monkeypatch.setattr(progress._live, "auto_refresh", False)
    with progress:
        progress.start_phase("Fetching Documents")
        assert "⠋" in output.getvalue()
        assert progress._render_frame().plain == "⠋ Fetching Documents"
        monkeypatch.setattr(progress_bar.time, "monotonic", lambda: 10.16)
        progress._live.refresh()
        assert "⠙" in output.getvalue()
        progress.advance("Fetching Documents", 8)
        assert progress._render_frame().plain == "⠙ Fetching Documents · 8 documents"
        progress.start_phase("Generating Embeddings")
        progress.start_phase("Generating Embeddings", total=256)
        latest_row = output.getvalue().split("\x1b[2K")[-1]
        assert f"{'⣀' * 16} 0 / 256 chunks" in latest_row
        progress.advance("Generating Embeddings", 160)
        progress._live.refresh()
        latest_row = output.getvalue().split("\x1b[2K")[-1]
        assert "160 / 256 chunks" in latest_row
        assert f"{'⣿' * 10}{'⣀' * 6}" in latest_row
        assert "Fetching Documents" not in latest_row
        progress.start_phase("Custom phase", total=9)
        progress.advance("Custom phase", 2)
        progress._live.refresh()
        latest_row = output.getvalue().split("\x1b[2K")[-1]
        assert latest_row.rstrip().endswith("2 / 9")
        progress.finish_phase("Custom phase")

    assert not progress._live.is_started


@pytest.mark.parametrize("exc", [RuntimeError, KeyboardInterrupt])
def test_interrupted_progress_retains_last_count_and_unsubscribes(monkeypatch, exc):
    monkeypatch.setenv("TERM", "xterm-256color")
    output = _Terminal()
    target = Console(file=output, force_terminal=True, color_system=None)
    monkeypatch.setattr(progress_bar, "console", target)
    monkeypatch.delenv("CI", raising=False)

    bootstrap_logging("WARNING")
    with pytest.raises(exc, match="test interruption"):
        with progress_bar.create_phased_progress() as progress:
            progress.start_phase("Fetching Documents", total=12)
            progress.advance("Fetching Documents", 3)
            emit_status("Visible status")
            raise exc("test interruption")

    emit_status("No subscriber")
    assert not progress._live.is_started
    assert "Last progress: Fetching Documents · 3 / 12 documents" in output.getvalue()
    assert "Visible status" in output.getvalue()
    assert "No subscriber" not in output.getvalue()


def test_force_color_does_not_animate_a_pipe(monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("CI", raising=False)
    output = StringIO()
    target = Console(file=output)
    monkeypatch.setattr(progress_bar, "console", target)
    assert target.is_terminal

    with progress_bar.create_phased_progress() as progress:
        progress.start_phase("Fetching Documents")
        progress.finish_phase("Fetching Documents")

    text = output.getvalue()
    assert text.count("Fetching Documents") == 1
    assert "\x1b[?25" not in text
    assert "\x1b[2K" not in text
