"""Borderless terminal help for the Indexed Typer command tree."""

from __future__ import annotations

import inspect
import sys
from typing import Any

from rich.cells import cell_len
from rich.console import Console
from rich.padding import Padding
from rich.table import Table
from rich.text import Text
from typer._click.exceptions import UsageError
from typer.core import TyperGroup

from .usage_errors import UsageContext
from .utils import banner
from .utils.components.theme import locator_heading
from .utils.console import render_user_text
from .utils.simple_output import is_simple_output


def _paragraphs(target: Console, value: str) -> None:
    for paragraph in inspect.cleandoc(value).partition("\f")[0].split("\n\n"):
        lines = paragraph.splitlines()
        if lines and lines[0].strip() in {"\b", r"\b"}:
            body = "\n".join(lines[1:])
        elif any(line.startswith((" ", "\t")) for line in lines[1:]):
            body = paragraph
        else:
            body = " ".join(line.strip() for line in lines)
        if body:
            target.print()
            target.print(render_user_text(body, target=target))


def _section(target: Console, title: str, rows: list[tuple[str, str]]) -> None:
    target.print()
    target.print(locator_heading(title, target=target))
    # Keep options and their descriptions together at normal sizes. A long
    # option gets a full line so its spelling remains copyable on narrow TTYs.
    width = min(max(cell_len(name) for name, _ in rows), target.width // 2 - 2)
    for name, help_text in rows:
        term = render_user_text(name, "bold", target=target)
        description = render_user_text(help_text, target=target)
        # Typer adds its defaults, requirements and env vars to the help record.
        _, sep, extra = description.plain.rpartition("  [")
        if sep and extra.endswith("]"):
            description.stylize("dim", len(description.plain) - len(extra) - 1)
        description_width = target.width - width - 4
        if term.cell_len > width or (
            description_width < 30 and description.cell_len > description_width
        ):
            target.print(Padding(term, (0, 0, 0, 2)))
            if description.plain:
                target.print(Padding(description, (0, 0, 0, 4)))
        else:
            row = Table.grid(padding=(0, 2), expand=True)
            row.add_column(width=max(1, width))
            row.add_column(ratio=1)
            row.add_row(term, description)
            target.print(Padding(row, (0, 0, 0, 2)))


class IndexedHelpContext(UsageContext):
    def get_help(self) -> str:
        target = Console(width=self.terminal_width, highlight=False)
        command = self.command
        if (
            isinstance(command, IndexedRootGroup)
            and self.parent is None
            and banner.should_print_banner(
                json_mode=bool(self.meta.get("indexed.machine_help"))
                or is_simple_output()
            )
        ):
            banner.print_indexed_banner()

        with target.capture() as capture:
            usage = Text.assemble(("Usage: ", "dim"), (self.command_path, "bold"))
            usage.append(
                " " + " ".join(command.collect_usage_pieces(self)), style="dim"
            )
            target.print(usage)
            if command.help:
                _paragraphs(target, command.help)
            sections: dict[str, list[tuple[str, str]]] = {}
            if isinstance(command, TyperGroup):
                names = command.list_commands(self)
                if isinstance(command, IndexedRootGroup):
                    # Typer adds subgroups after commands, putting 'index create' last.
                    primary = {
                        "init": 0,
                        "install": 1,
                        "index create": 2,
                        "index search": 3,
                    }
                    names.sort(key=lambda name: primary.get(name, 4))
                for name in names:
                    child = command.get_command(self, name)
                    if child is None or child.hidden:
                        continue
                    title = getattr(child, "rich_help_panel", None) or "Commands"
                    summary = (
                        (child.short_help or child.help or "")
                        .partition("\f")[0]
                        .split("\n\n")[0]
                    )
                    sections.setdefault(title, []).append(
                        (name, " ".join(summary.split()))
                    )
            for param in command.get_params(self):
                record = param.get_help_record(self)
                if record is not None:
                    default = (
                        "Arguments"
                        if param.param_type_name == "argument"
                        else "Options"
                    )
                    title = getattr(param, "rich_help_panel", None) or default
                    sections.setdefault(title, []).append(record)
            for title, rows in sections.items():
                _section(target, title, rows)
            if command.epilog:
                _paragraphs(target, command.epilog)
        return "\n".join(line.rstrip() for line in capture.get().splitlines())


class IndexedGroup(TyperGroup):
    """Use Indexed help contexts on this CLI's materialized commands and aliases."""

    context_class = IndexedHelpContext

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        children = list(self.commands.values())
        while children:
            child = children.pop()
            child.context_class = IndexedHelpContext
            if isinstance(child, TyperGroup):
                children.extend(child.commands.values())


def _runs_mcp_server(group: Any, ctx: Any, args: list[str]) -> bool:
    """Whether ``indexed mcp ARGS`` means ``run``, which is also the default."""
    try:
        _, rest, _ = group.make_parser(ctx).parse_args(list(args))
    except UsageError:  # reported later, by the command itself
        return False
    return rest[:1] in ([], ["run"])


class IndexedRootGroup(IndexedGroup):
    """The main CLI shows its wordmark on interactive root help."""

    def main(self, args=None, *pargs, **kwargs):
        from .output_runner import is_machine_run, run

        line = sys.argv[1:] if args is None else list(args)
        if not is_machine_run(self, line):
            return super().main(args, *pargs, **kwargs)
        prog_name = pargs[0] if pargs else kwargs.pop("prog_name", None)
        return run(self, line, super().main, prog_name=prog_name, **kwargs)

    def parse_args(self, ctx, args):
        # --help is eager and runs before --simple-output's callback.
        ctx.meta["indexed.machine_help"] = "--simple-output" in args or "--json" in args
        return super().parse_args(ctx, args)

    def resolve_command(self, ctx, args):
        name, command, remaining = super().resolve_command(ctx, args)
        ctx.meta["indexed.protocol_stdout"] = name in {"lsp", "mcp run"} or (
            name == "mcp" and _runs_mcp_server(command, ctx, remaining)
        )
        return name, command, remaining
