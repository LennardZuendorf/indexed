"""Report Indexed command-line usage errors with the invoked route."""

from collections.abc import Sequence
import sys
from textwrap import fill
from types import TracebackType

from rich.text import Text
from typer import Abort, Context, Typer, echo
from typer._click.exceptions import ClickException, NoArgsIsHelpError, UsageError
from typer.core import HAS_RICH, TyperGroup

from .utils.components.info_row import print_fact_rows
from .utils.components.theme import get_error_style, locator_heading
from .utils.console import can_encode, log_console, render_user_text


class UsageContext(Context):
    """Keep the leaf route when Typer's option parser omits it."""

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        tb: TracebackType | None,
    ) -> bool | None:
        if isinstance(exc_value, UsageError) and exc_value.ctx is None:
            exc_value.ctx = self
            exc_value.cmd = self.command
        return super().__exit__(exc_type, exc_value, tb)


def run_cli(app: Typer, args: Sequence[str] | None = None) -> None:
    """Run a console script with Indexed usage reports and Typer exit codes."""
    try:
        exit_code = app(args=args, standalone_mode=False)
    except UsageError as exc:
        print_usage_error(exc)
        exit_code = exc.exit_code
    except ClickException as exc:
        if HAS_RICH and app.rich_markup_mode is not None:
            from typer.rich_utils import rich_format_error

            rich_format_error(exc)
        else:
            exc.show()
        exit_code = exc.exit_code
    except Abort:
        if HAS_RICH and app.rich_markup_mode is not None:
            from typer.rich_utils import rich_abort_error

            rich_abort_error()
        else:
            echo("Aborted!", err=True)
        exit_code = 1

    if isinstance(exit_code, int):
        sys.exit(exit_code)


def print_usage_error(error: UsageError) -> None:
    """Keep the parser's reason and give a copyable help command on stderr."""
    ctx = error.ctx
    route = ctx.command_path if ctx is not None else "indexed"
    reason = error.format_message()
    target = log_console
    rows = []
    if ctx is not None and isinstance(ctx.command, TyperGroup):
        if isinstance(error, NoArgsIsHelpError) or error.message == "Missing command.":
            create = ctx.info_name in {"create", "index create"}
            reason = "Choose a collection source" if create else "Choose a subcommand"
            commands = [
                name
                for name, command in ctx.command.commands.items()
                if not command.hidden
            ]
            if commands:
                label = "Sources" if create else "Commands"
                listing = fill(
                    ", ".join(commands),
                    width=max(1, target.width - len(label) - 4),
                    break_long_words=False,
                    break_on_hyphens=False,
                )
                rows.append((label, listing))
    help_option = (
        ctx.help_option_names[0] if ctx and ctx.help_option_names else "--help"
    )
    rows.append(("Help", f"{route} {help_option}"))

    target.print(locator_heading(route, target=target), soft_wrap=True)
    label = "✗ Error" if can_encode(target, "✗") else "Error"
    target.print(
        Text.assemble(
            (label, get_error_style()), "  ", render_user_text(reason, target=target)
        )
    )
    print_fact_rows(target, rows)
