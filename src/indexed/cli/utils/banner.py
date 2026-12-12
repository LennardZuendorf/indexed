"""The INDEXED terminal wordmark.

The banner is the wordmark's terminal form: the ``INDEXED`` ASCII art in the
terminal's own default foreground. It carries no colour of its own — cobalt
(``#2340FF``) is graphics-only and never text on a dark terminal — so it reads
correctly on light and dark themes and never competes with command output.

It goes to stderr, because stdout is the machine stream: under ``--json`` /
``--simple-output`` it holds the payload and nothing else.
"""

from __future__ import annotations

import os
import sys

from art import text2art
from rich.console import Console
from rich.text import Text

from .console import can_encode

# The `tarty1` art is 9 columns per glyph. Below this width Rich wraps it and
# it stops reading as a mark, so a narrow terminal simply gets no banner.
MIN_BANNER_WIDTH = 72


def should_print_banner(*, json_mode: bool = False) -> bool:
    """Decide whether this invocation gets the wordmark.

    The banner is decoration, so it is shown only where a human is watching:
    never into a pipe, never beside a machine payload (``--json`` or
    ``--simple-output``), never in CI, and never in a terminal too narrow to
    hold the art on one line.
    """
    if json_mode or "--json" in sys.argv:
        return False
    if os.getenv("CI"):
        return False
    stderr = Console(stderr=True)
    stdout = Console()
    return stderr.width >= MIN_BANNER_WIDTH and all(
        target.is_terminal and target.file.isatty() for target in (stdout, stderr)
    )


def print_indexed_banner() -> None:
    """Print the ``INDEXED`` ASCII art in the terminal's default foreground."""
    console = Console(stderr=True)
    wordmark = text2art("INDEXED", font="tarty1").rstrip("\n")
    if not can_encode(console, wordmark):
        return
    console.print()
    console.print(Text(wordmark))
    console.print()
