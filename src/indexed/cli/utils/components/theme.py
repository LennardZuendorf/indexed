"""CLI Design System Theme Constants.

This module defines all color, style, and layout constants used throughout
the CLI for consistent visual design.
"""

from rich.console import Console
from rich.text import Text

from ..console import can_encode, console, render_user_text


def graphics_style(target: Console) -> str:
    """Use cobalt on terminal graphics and let the user's terminal style text."""
    return "color(27)" if target.color_system == "256" else "#2340FF"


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

_WHITE = "default"
_ERROR_COLOR = "red"
_WARNING_COLOR = "yellow"
_SUCCESS_COLOR = "green"

# Text hierarchy styles
_ACCENT_STYLE = "bold"
_TITLE_STYLE = "bold"  # Card titles, collection names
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


# Padding inside panels/cards (vertical, horizontal)
def get_card_padding() -> tuple[int, int]:
    """Get padding for cards (vertical, horizontal)."""
    return (0, 1)


# Label width for info rows (characters)
def get_info_row_label_width() -> int:
    """Get width for info row labels in characters."""
    return 10


# Card widths. The max is sized so a realistic v2 engine descriptor
# ("v2 · huggingface · sentence-transformers/all-MiniLM-L6-v2 · faiss", 65
# chars) still renders on one line beside its label on a wide terminal (R2).
_DETAIL_CARD_MAX_WIDTH = 120


def get_detail_card_width() -> int:
    """Get width for detail cards, sized to the terminal.

    Derives from the shared console's live width so narrow terminals don't
    wrap/overflow and wide terminals don't get an absurdly stretched card,
    capped at ``_DETAIL_CARD_MAX_WIDTH``.
    """
    return min(_DETAIL_CARD_MAX_WIDTH, console.width)


def get_grid_card_min_width() -> int:
    """Get minimum width for grid cards."""
    return 30


# ============================================================================
# Border Styles
# ============================================================================


# Default border style for all cards (grey/dim to match Typer's help style)
def get_card_border_style() -> str:
    """Get border style for cards."""
    return "dim"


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


def get_default_style() -> str:
    """Get style string for default text."""
    return _WHITE


def get_secondary_style() -> str:
    """Get style string for secondary text."""
    return _SECONDARY_STYLE


def get_title_style() -> str:
    """Get style string for titles."""
    return _TITLE_STYLE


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


# ============================================================================
# Rich Theme for Typer Help
# ============================================================================


def get_help_theme_styles() -> dict[str, str]:
    """Get Rich theme styles for Typer help menu customization.

    This theme ensures consistent styling with our design system:
    - Command description (docstring) is bold, in the terminal's own colour
    - Grey borders matching Typer's default
    - Consistent text hierarchy
    """
    return {
        # Command description/docstring - bold, terminal default colour
        "argparse.text": _ACCENT_STYLE,
    }
