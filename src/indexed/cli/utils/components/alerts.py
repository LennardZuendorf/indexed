"""Short, labeled terminal status lines."""

from rich.text import Text

from ..console import can_encode, console, render_user_text
from .theme import get_error_style, get_success_style, get_warning_style

ICON_SUCCESS = "✓"
ICON_ERROR = "✗"
ICON_WARNING = "!"
ICON_INFO = "ℹ"


def _notice(icon: str, label: str, style: str, message: str) -> None:
    prefix = f"{icon} {label}" if can_encode(console, icon) else label
    line = Text.assemble(
        (prefix, style), "  ", render_user_text(message, target=console)
    )
    console.print(line)


def print_success(message: str) -> None:
    _notice(ICON_SUCCESS, "OK", get_success_style(), message)


def print_error(message: str) -> None:
    from ... import output

    output.note(message)
    _notice(ICON_ERROR, "Error", get_error_style(), message)


def print_warning(message: str) -> None:
    _notice(ICON_WARNING, "Warning", get_warning_style(), message)


def print_info(message: str) -> None:
    _notice(ICON_INFO, "Info", "dim", message)
