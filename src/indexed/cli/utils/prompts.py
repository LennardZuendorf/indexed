"""The one place to ask a person; callers check :func:`can_prompt` first."""

from __future__ import annotations

import os
import re
import sys
from typing import Any, Callable, NoReturn, Sequence

import typer

from indexed.protocols.cli_output import ErrorCode

from .. import output
from .components import print_error
from .console import console, strip_control
from .simple_output import is_simple_output

CANCEL_EXIT_CODE = 130


def can_prompt() -> bool:
    """True only for a person at a terminal who did not ask for machine output."""
    if is_simple_output() or _env_flag("INDEXED_NO_INPUT") or _env_flag("CI"):
        return False
    try:
        # None when the process started with the stream closed.
        return all(s is not None and s.isatty() for s in (sys.stdin, sys.stdout))
    except ValueError:  # closed after startup
        return False


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").lower() not in ("", "0", "false", "no")


def refuse(
    message: str, code: ErrorCode = "missing_argument", *, hint: str | None = None
) -> NoReturn:
    """Stop a run that cannot prompt; ``message`` names what supplies the value."""
    if hint is None:
        # Guessed from the message: pass ``hint`` when it quotes user text.
        named = re.search(r"--[a-z][a-z-]*|\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b", message)
        hint = named[0] if named else None
    output.error(code, message, hint)
    if is_simple_output():
        # stdout carries only the machine payload.
        typer.echo(f"Error: {message}", err=True)
    else:
        print_error(message)
    raise typer.Exit(1)


def _ask(question: Callable[[Any], Any], raise_eof: bool = False) -> Any:
    import questionary

    try:
        return question(questionary).unsafe_ask()
    except (KeyboardInterrupt, EOFError) as stopped:
        # A caller that can name what to set instead takes end of input itself.
        if raise_eof and isinstance(stopped, EOFError):
            raise
        console.print("Cancelled")
        raise typer.Exit(CANCEL_EXIT_CODE) from None


def select(
    message: str, choices: Sequence[tuple[str, str]], default: str | None = None
) -> str:
    """Pick one of ``(value, label)`` with the arrow keys."""
    return _ask(
        lambda q: q.select(
            message,
            choices=[q.Choice(strip_control(label), value) for value, label in choices],
            default=default,
        )
    )


def checkbox(
    message: str,
    choices: Sequence[tuple[str, str]],
    *,
    required: bool = True,
    checked: Sequence[str] = (),
) -> list[str]:
    """Pick any number of ``(value, label)``; at least one unless not ``required``."""

    def validate(picked: list[str]) -> bool | str:
        return bool(picked) or not required or "Pick at least one (space)"

    return _ask(
        lambda q: q.checkbox(
            strip_control(message),
            choices=[
                q.Choice(strip_control(label), value, checked=value in checked)
                for value, label in choices
            ],
            validate=validate,
        )
    )


def text(
    message: str,
    default: str = "",
    *,
    required: bool = False,
    path: bool = False,
    raise_eof: bool = False,
) -> str:
    def validate(value: str) -> bool | str:
        return bool(value.strip()) or not required or "A value is required"

    def question(q: Any) -> Any:
        ask = q.path if path else q.text
        return ask(message, default=default, validate=validate)

    answer = _ask(question, raise_eof).strip()
    # questionary drops a trailing separator, which leaves "/" empty.
    return os.sep if path and required and not answer else answer


def secret(message: str, *, raise_eof: bool = False) -> str:
    return _ask(
        lambda q: q.password(
            message, validate=lambda v: bool(v.strip()) or "A value is required"
        ),
        raise_eof,
    ).strip()


def confirm(message: str, default: bool = False, *, raise_eof: bool = False) -> bool:
    return _ask(lambda q: q.confirm(strip_control(message), default=default), raise_eof)


def autocomplete(message: str, choices: Sequence[str]) -> str:
    return _ask(
        lambda q: q.autocomplete(
            message,
            choices=list(choices),
            match_middle=True,
            validate=lambda v: v in choices or "Pick one from the list (tab)",
        )
    ).strip()


def missing_argument(ctx: typer.Context, name: str) -> Exception:
    """The parser's own missing-argument error, for a run that cannot prompt."""
    from typer._click.exceptions import MissingParameter

    param = next(p for p in ctx.command.params if p.name == name)
    return MissingParameter(ctx=ctx, param=param)
