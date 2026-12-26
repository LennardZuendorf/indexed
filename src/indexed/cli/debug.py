"""Hidden debug command for build and environment diagnostics."""

from __future__ import annotations

import platform
import sys

import typer
from rich.text import Text

from . import output
from .utils.console import console
from .utils.components.info_row import print_fact_rows
from .utils.components.theme import locator_heading


def _pkg_version(name: str) -> str:
    """Return installed version of *name*, or 'not installed'."""
    from indexed.utils.version import installed_version

    return installed_version(name, fallback="not installed")


# External runtime dependencies surfaced in `indexed debug`. All internal code
# ships in the single `indexed-sh` distribution (shown as Version above), so
# there are no per-package internal versions to report.
_EXTERNAL_DEPS: list[tuple[str, str]] = [
    ("sentence-transformers", "sentence-transformers"),
    ("llama-index-core", "llama-index-core"),
    ("docling", "docling"),
    ("torch", "torch"),
    ("typer", "typer"),
    ("fastmcp", "fastmcp"),
    ("pydantic", "pydantic"),
    ("rich", "rich"),
]


def debug(
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show release version, Python environment, and dependency versions."""
    app_version = _pkg_version("indexed-sh")

    rows_build: list[tuple[str, str]] = [
        ("Version", app_version),
    ]

    rows_env: list[tuple[str, str]] = [
        (
            "Python",
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        ),
        ("Platform", platform.platform()),
        ("Executable", sys.executable),
    ]

    rows_deps: list[tuple[str, str]] = [
        (label, _pkg_version(pkg)) for label, pkg in _EXTERNAL_DEPS
    ]

    if json_output or output.active():
        import json as json_mod

        data = {
            "build": dict(rows_build),
            "environment": dict(rows_env),
            "dependencies": dict(rows_deps),
        }
        if output.active():
            output.set_data(data)
        else:
            console.print_json(json_mod.dumps(data))
        return

    console.print(locator_heading("Indexed Debug Info", target=console))
    for section, rows in (
        ("Build", rows_build),
        ("Environment", rows_env),
        ("Dependencies", rows_deps),
    ):
        console.print()
        console.print(Text(f"  {section}", style="bold"))
        print_fact_rows(console, rows, indent=4)
