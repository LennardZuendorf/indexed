"""Reusable Rich Components for CLI Design System.

This package provides centralized, reusable components for building
consistent and beautiful terminal UIs with Rich.

Human-facing commands share typography, status colors and compact terminal layouts.
"""

from .theme import (
    # Helpers
    get_error_style,
    get_warning_style,
    get_success_style,
    get_info_style,
    get_accent_style,
    get_label_style,
    get_heading_style,
    get_secondary_style,
    get_info_row_label_width,
    get_value_style,
    get_dim_style,
)

from .alerts import (
    print_success,
    print_error,
    print_warning,
    print_info,
    ICON_SUCCESS,
    ICON_ERROR,
    ICON_WARNING,
    ICON_INFO,
)

from .info_row import (
    create_info_row,
)

from .summary import (
    create_summary,
)

__all__ = [
    # Theme
    "get_error_style",
    "get_warning_style",
    "get_success_style",
    "get_info_style",
    "get_accent_style",
    "get_label_style",
    "get_heading_style",
    "get_secondary_style",
    "get_info_row_label_width",
    "get_value_style",
    "get_dim_style",
    # Alerts
    "print_success",
    "print_error",
    "print_warning",
    "print_info",
    "ICON_SUCCESS",
    "ICON_ERROR",
    "ICON_WARNING",
    "ICON_INFO",
    # Info Rows
    "create_info_row",
    # Summary
    "create_summary",
]
