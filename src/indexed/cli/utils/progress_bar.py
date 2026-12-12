"""Phased progress for interactive terminals and static output streams."""

import os
import time
from dataclasses import dataclass
from typing import Self, Sequence

from rich.live import Live
from rich.text import Text

from indexed.utils import subscribe_status, unsubscribe_status

from indexed.cli.utils.components.theme import graphics_style, locator_heading
from indexed.cli.utils.console import can_encode, console, render_user_text

_SPINNER = "⠋⠙⠸⢰⣠⣄⡆⠇"
_FRAME_INTERVAL = 0.14
_BAR_WIDTH = 16
_UNITS = {"Fetching Documents": "documents", "Generating Embeddings": "chunks"}


def is_interactive() -> bool:
    return (
        not os.getenv("CI")
        and console.is_terminal
        and console.file.isatty()
        and console.is_interactive
    )


@dataclass
class _Phase:
    name: str
    started_at: float
    total: int | None
    completed: int = 0

    def count(self) -> str:
        if self.total is None and not self.completed:
            return ""
        count = str(self.completed)
        if self.total is not None:
            count += f" / {self.total}"
        unit = _UNITS.get(self.name)
        return f"{count} {unit}" if unit else count


class PlainPhasedProgress:
    """Append phase changes and reported counts without terminal redraws."""

    def __init__(self, title: str | Text | None = None, show_bar: bool = True) -> None:
        self._title = title
        self._show_bar = show_bar
        self._phase: _Phase | None = None
        self._last_measured: _Phase | None = None
        self._sub_token: int | None = None

    def __enter__(self) -> Self:
        self._phase = self._last_measured = None
        if self._title:
            title = self._title
            console.print(
                render_user_text(title, target=console)
                if isinstance(title, str)
                else title
            )
        self._sub_token = subscribe_status(self.log)
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if self._sub_token is not None:
            unsubscribe_status(self._sub_token)
            self._sub_token = None
        last_measured = self._last_measured
        if exc_type is not None and last_measured is not None and last_measured.count():
            divider = " · " if can_encode(console, "·") else " - "
            console.print(
                render_user_text(
                    f"    Last progress: {last_measured.name}{divider}{last_measured.count()}",
                    style="dim",
                    target=console,
                )
            )
        self._phase = None

    def start_phase(self, name: str, total: int | None = None) -> None:
        if self._sub_token is None:
            return
        if self._phase is not None and self._phase.name == name:
            if total is not None:
                first_total = self._phase.total is None
                self._phase.total = total
                self._last_measured = self._phase
                if first_total:
                    self._show_total()
            return
        phase = _Phase(name, time.monotonic(), total)
        self._phase = phase
        if total is not None:
            self._last_measured = phase
        self._show_start(phase)

    def _show_start(self, phase: _Phase) -> None:
        console.print(self._phase_label(phase, ">"))

    def _show_total(self) -> None:
        """Static output includes the total in the final count."""

    def advance(self, name: str, amount: int = 1) -> None:
        phase = self._phase
        if phase is not None and phase.name == name:
            phase.completed += amount
            self._last_measured = phase

    def finish_phase(self, name: str, *, transient: bool = False) -> None:
        phase = self._phase
        if phase is None or phase.name != name:
            return
        self._phase = None
        self._show_finish(phase, transient)

    def _show_finish(self, phase: _Phase, transient: bool) -> None:
        if not transient and phase.count():
            console.print(self._finished_label(phase))

    def log(self, message: str) -> None:
        if self._sub_token is not None:
            console.print(
                render_user_text(f"    {message}", style="dim", target=console)
            )

    @staticmethod
    def _phase_label(
        phase: _Phase, marker: str, style: str = "", *, show_count: bool = False
    ) -> Text:
        title, _, detail = phase.name.partition("\n")
        if not can_encode(console, title):
            title = title.replace("…", "...")
        label = Text.assemble(
            (marker, style), " ", render_user_text(title, target=console)
        )
        if show_count and (count := phase.count()):
            divider = " · " if can_encode(console, "·") else " - "
            label.append(f"{divider}{count}", style="dim")
        if detail:
            label.append("\n  ")
            label.append_text(render_user_text(detail, style="dim", target=console))
        return label

    def _finished_label(self, phase: _Phase) -> Text:
        marker = "✓" if can_encode(console, "✓") else "OK"
        return self._phase_label(phase, marker, "green", show_count=True)


class RichPhasedProgress(PlainPhasedProgress):
    """Replace the current phase in place with a single live renderer."""

    def __init__(self, title: str | Text | None = None, show_bar: bool = True) -> None:
        super().__init__(title, show_bar)
        self._live = Live(
            console=console,
            get_renderable=self._render_frame,
            refresh_per_second=1 / _FRAME_INTERVAL,
            redirect_stdout=False,
            redirect_stderr=False,
            transient=True,
        )

    def __enter__(self) -> Self:
        super().__enter__()
        self._live.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        # Stop redraws before printing the final, persistent diagnostic.
        try:
            self._live.stop()
        finally:
            super().__exit__(exc_type, exc_value, traceback)

    def _show_start(self, phase: _Phase) -> None:
        self._live.refresh()

    def _show_total(self) -> None:
        self._live.refresh()

    def _show_finish(self, phase: _Phase, transient: bool) -> None:
        self._live.refresh()
        if not transient:
            console.print(self._finished_label(phase))

    def _render_frame(self) -> Text:
        phase = self._phase
        if phase is None:
            return Text()
        graphic = graphics_style(console)
        if phase.total is not None and self._show_bar:
            fill = _BAR_WIDTH * phase.completed // phase.total if phase.total > 0 else 0
            fill = min(max(fill, 0), _BAR_WIDTH)
            full, empty = "⣿⣀" if can_encode(console, "⣿⣀") else "#-"
            count = phase.count()
            label = render_user_text(phase.name, target=console)
            available = console.width - _BAR_WIDTH - len(count) - 2
            if available > 0:
                overflow = "ellipsis" if can_encode(console, "…") else "crop"
                label.truncate(available, overflow=overflow)
            return Text.assemble(
                label,
                " ",
                (full * fill, graphic),
                (empty * (_BAR_WIDTH - fill), "dim"),
                " ",
                count,
            )

        frame = int((time.monotonic() - phase.started_at) / _FRAME_INTERVAL)
        marker = (
            _SPINNER[frame % len(_SPINNER)] if can_encode(console, _SPINNER) else ">"
        )
        return self._phase_label(phase, marker, graphic, show_count=phase.completed > 0)


def create_phased_progress(
    title: str | Text | None = None,
    show_bar: bool = True,
) -> PlainPhasedProgress:
    if is_interactive():
        return RichPhasedProgress(title, show_bar)
    return PlainPhasedProgress(title, show_bar)


def build_progress_title(verb: str, collection: str, source_display: str = "") -> Text:
    return locator_heading(
        f"{verb} collection '{collection}'", source_display, target=console
    )


def build_search_scope_label(query: str, collections: Sequence[str]) -> str:
    """Describe the selected scope for an in-flight search."""
    count = len(collections)
    noun = "collection" if count == 1 else "collections"
    return f"Searching {count} {noun}…\n{', '.join(collections)}"
