"""CLI Design System Theme Constants.

This module defines all color, style, and layout constants used throughout
the CLI for consistent visual design.
"""

from rich.console import Console
from rich.text import Text

from ..console import can_encode, console, render_user_text


_GRAPHICS_PALETTE = {
    "standard": "color(12)",
    "256": "color(27)",
    "windows": "color(4)",
    "truecolor": "#2340FF",
}


def graphics_style(target: Console) -> str:
    """Use cobalt on terminal graphics and let the user's terminal style text."""
    # Rich caches ANSI codes on the parsed style without keying on color depth.
    return _GRAPHICS_PALETTE.get(target.color_system or "", "")


def locator_heading(
    title: str, detail: str = "", *, target: Console | None = None
) -> Text:
    target = target or console
    line = Text()
    if can_encode(target, "⌜▪⌟"):
        line.append("⌜", "dim")
        line.append("▪", graphics_style(target))
        line.append("⌟ ", "dim")
    line.append_text(render_user_text(title, style="bold", target=target))
    if detail:
        line.append("  ")
        line.append_text(render_user_text(detail, style="dim", target=target))
    return line


# ============================================================================
# Color Palette — v10 "Locator" identity
# ============================================================================
#
# Text is the terminal's own foreground (``default``), never a brand hex: cobalt
# ``#2340FF`` is graphics-only (meter fill, current-step marker) because it sits
# at 3.0:1 on a dark terminal. Emphasis comes from weight and the ``dim``
# attribute, which both track whatever theme the user runs; states keep the
# semantic three (green/yellow/red) so they mean the same thing everywhere.

_ERROR_COLOR = "red"
_WARNING_COLOR = "yellow"
_SUCCESS_COLOR = "green"

# Text hierarchy styles
_ACCENT_STYLE = "bold"
_HEADING_STYLE = "bold"  # Section headings and main titles
_LABEL_STYLE = "dim"  # Left-side labels
_VALUE_STYLE = "default"  # Right-side values
_SECONDARY_STYLE = "dim"  # Helper text, hints
_DIM_STYLE = "dim"  # Helper text, hints

# Status Styles
_INFO_STYLE = "dim"
_SUCCESS_STYLE = f"bold {_SUCCESS_COLOR}"
_ERROR_STYLE = f"bold {_ERROR_COLOR}"
_WARNING_STYLE = f"bold {_WARNING_COLOR}"


# ============================================================================
# Layout Constants
# ============================================================================


# Label width for info rows (characters)
def get_info_row_label_width() -> int:
    """Get width for info row labels in characters."""
    return 10


# ============================================================================
# Helper Functions
# ============================================================================


def get_error_style() -> str:
    """Get style string for error messages."""
    return _ERROR_STYLE


def get_warning_style() -> str:
    """Get style string for warning messages."""
    return _WARNING_STYLE


def get_success_style() -> str:
    """Get style string for success messages."""
    return _SUCCESS_STYLE


def get_accent_style() -> str:
    """Get style string for accent/emphasis text."""
    return _ACCENT_STYLE


def get_label_style() -> str:
    """Get style string for labels."""
    return _LABEL_STYLE


def get_secondary_style() -> str:
    """Get style string for secondary text."""
    return _SECONDARY_STYLE


def get_dim_style() -> str:
    """
    Return the style used for dim (less prominent) text.

    Returns:
        style (str): Console style string for dim text (uses the dim color with non-bold formatting).
    """
    return _DIM_STYLE


def get_info_style() -> str:
    """
    Provide the style string used for informational messages.

    Returns:
        style (str): The style string applied to info/status text.
    """
    return _INFO_STYLE


def get_heading_style() -> str:
    """
    Style used for section headings and main titles.

    Returns:
        str: The style string applied to headings and primary titles.
    """
    return _HEADING_STYLE


def get_value_style() -> str:
    """Get style string for values."""
    return _VALUE_STYLE
