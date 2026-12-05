"""The plain INDEXED banner and the one-line CLI header (Indexed v10 identity).

The banner is terminal furniture, not rendered brand graphics, so it renders in
the terminal's own default foreground: no blue-to-cyan gradient, and never
cobalt. Cobalt ``#2340FF`` is reserved for graphics — meter fills and the
current-step marker in rendered output — because it reaches only 3.0:1 as text
on a dark terminal.

Where it shows is deliberately narrow: a bare ``indexed`` and the first
``indexed init``. It never prints when stderr is not a TTY, in CI, with a
machine payload (``--json``/``--simple-output``), or in a terminal narrower
than 72 columns, where the art would wrap into noise.
"""

from __future__ import annotations

import os
import shutil
import sys
from typing import Optional, Sequence, TextIO

from art import text2art
from rich.console import Console
from rich.text import Text

#: Below this many columns the 6-line art wraps and stops being a mark.
MIN_BANNER_WIDTH = 72

#: Env var a script or harness can set to silence the banner outright.
NO_BANNER_ENV = "INDEXED_NO_BANNER"


def banner_enabled(
    argv: Optional[Sequence[str]] = None,
    stream: Optional[TextIO] = None,
    width: Optional[int] = None,
) -> bool:
    """Whether the banner may print for this invocation.

    Checked at print time (not at import) so tests and callers can reason about
    one call without process state. ``argv``, ``stream`` and ``width`` are
    injectable only to make that check testable; production callers pass none.
    """
    out = stream if stream is not None else sys.stderr
    if not out.isatty():
        return False
    if os.environ.get(NO_BANNER_ENV):
        return False
    if _is_ci():
        return False
    args = list(sys.argv if argv is None else argv)
    if any(flag in args for flag in ("--json", "--simple-output")):
        return False
    columns = width if width is not None else shutil.get_terminal_size().columns
    return columns >= MIN_BANNER_WIDTH


def _is_ci() -> bool:
    """CI is detected by the conventional ``CI`` variable, minus its off values."""
    value = os.environ.get("CI", "").strip().lower()
    return bool(value) and value not in ("0", "false", "no")


def print_indexed_banner(console: Optional[Console] = None) -> bool:
    """Print the INDEXED art in the terminal's default foreground.

    Returns whether anything was printed, so a caller that only wants the
    banner on a first run can gate on it without repeating the visibility
    rules. Output always goes to stderr: stdout is the command's payload.
    """
    if not banner_enabled():
        return False

    console = console if console is not None else Console(stderr=True)
    ascii_art = text2art("INDEXED", font="tarty1").strip("\n")

    # Unstyled Text: Rich emits no colour codes, so the art inherits the
    # terminal's default foreground (white on the Ink-dark terminal ground).
    console.print()
    console.print(Text(ascii_art))
    console.print()
    return True


def print_cli_header(console: Optional[Console] = None) -> None:
    """Print the one-line header used where the full banner would be too much.

    Same visibility rules as the banner (TTY, width, CI, machine output), so a
    piped or scripted invocation stays silent.
    """
    if not banner_enabled():
        return

    console = console if console is not None else Console(stderr=True)
    console.print(Text("indexed · Context for coding agents.", style="dim"))
