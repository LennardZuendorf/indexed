"""Info Row Component for consistent label-value display.

This module provides a reusable component for displaying label-value pairs
with consistent formatting and alignment across all CLI commands.
"""

from collections.abc import Sequence

from rich.console import Console
from rich.text import Text

from indexed.core.result_identity import strip_control

from ..console import render_user_text
from .theme import get_info_row_label_width, get_label_style, get_value_style


def create_info_row(label: str, value: str) -> Text:
    """Create a consistently formatted info row with grey label and white value.

    This is the foundation for all label-value displays in the CLI. It ensures
    consistent alignment, spacing, and styling across all commands.

    Args:
        label: The label text (will be styled dim/grey)
        value: The value text (will be styled normal/white)

    Returns:
        Text object with formatted label and value

    Example:
        >>> row = create_info_row("Docs", "13")
        >>> # Renders as: "Docs      13"
        >>> #              ^^^^      ^^
        >>> #              grey      white
    """
    # Pad label to consistent width for alignment
    padded_label = f"{label:<{get_info_row_label_width()}}"
    return Text(padded_label, style=get_label_style()) + Text(
        value, style=get_value_style()
    )


def print_fact_rows(
    target: Console, rows: Sequence[tuple[str, str]], *, indent: int = 2
) -> None:
    """Align literal facts and keep long paths and commands copyable."""
    labels = [
        render_user_text(strip_control(label), get_label_style(), target=target)
        for label, _ in rows
    ]
    width = max((label.cell_len for label in labels), default=0)
    continuation = Text("\n" + " " * (indent + width + 2))
    for name, (_, value) in zip(labels, rows, strict=True):
        row = Text(" " * indent)
        name.pad_right(width - name.cell_len + 2)
        row.append_text(name)
        literal = render_user_text(
            value.replace("\r", ""), get_value_style(), target=target
        )
        row.append_text(continuation.join(literal.split("\n", allow_blank=True)))
        target.print(row, soft_wrap=True)
