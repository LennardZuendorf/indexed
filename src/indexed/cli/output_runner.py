"""Run a ``--output json`` command: one envelope, all other stdout moved aside."""

from __future__ import annotations

import io
import json
import os
import sys
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Generator, Mapping, Sequence

from typer._click.exceptions import (
    ClickException,
    MissingParameter,
    NoArgsIsHelpError,
    NoSuchOption,
    UsageError,
)
from typer.core import TyperGroup
from typer.exceptions import Abort

from indexed.protocols.cli_output import CLI_SCHEMA, CliEnvelope

from . import output
from .installer.spec import HOSTS
from .utils.simple_output import forced_simple_output, print_json

OUTPUT_ENV = "INDEXED_OUTPUT"

#: These speak a protocol on stdout, so ``--output json`` changes nothing.
_EXCLUDED = frozenset({"mcp", "mcp run", "mcp dev", "lsp"})
#: Every command that reports into the envelope; a new one is added here.
_COVERED = frozenset(
    {
        "indexed",
        "init",
        "debug",
        "install",
        *(f"install {host}" for host in HOSTS),
        "index create",
        "index create files",
        "index create jira",
        "index create confluence",
        "index create outline",
        "index create notion",
        "index create github",
        "index create slack",
        "graph open",
        "graph export",
        "index links",
        "index trail",
        "index search",
        "index expand",
        "index inspect",
        "index update",
        "index watch",
        "index remove",
        "index docs",
        "index history search",
        "index history open",
        "index navigate",
        "config get",
        "config set",
        "config list",
        "config validate",
        "runtime status",
        "runtime stop",
        "mcp inspect",
        "mcp docs",
        "info docs",
        "info license",
    }
)
#: One compact line per update pass, not one document per run.
_STREAMING = "index watch"
_INDEX_ALIASES = frozenset(
    {"search", "expand", "inspect", "update", "watch", "remove", "create"}
)


@dataclass
class Route:
    tokens: list[str]
    command: Any
    ctx: Any
    #: Arguments left for the command itself.
    args: list[str]
    #: False when the parser will refuse this line.
    ok: bool

    @property
    def name(self) -> str:
        words = " ".join(self.tokens).split()
        if not words:
            return "indexed"
        if words[0] == "knowledge":
            words[0] = "index"
        if words[0] in _INDEX_ALIASES:
            words.insert(0, "index")
        if words[0] in ("docs", "license"):
            words.insert(0, "info")
        return " ".join(words)


def _root_options(root: Any, args: Sequence[str]) -> list[tuple[str, str | None]]:
    """The options typed before the command, with their values."""
    takes_value = {
        opt
        for param in root.params
        if not getattr(param, "is_flag", False)
        for opt in param.opts
    }
    found: list[tuple[str, str | None]] = []
    words = iter(args)
    for word in words:
        if word == "--" or not word.startswith("-"):
            break
        name, equals, value = word.partition("=")
        if not equals and name in takes_value:
            value = next(words, "")
        found.append((name, value or None))
    return found


def _wants_json(root: Any, args: Sequence[str], env: Mapping[str, str]) -> bool:
    chosen = [value for name, value in _root_options(root, args) if name == "--output"]
    value = chosen[-1] if chosen else env.get(OUTPUT_ENV)
    return (value or "").strip().lower() == "json"


def resolve_route(root: Any, args: Sequence[str]) -> Route:
    """Follow the command tree as the parser will, without running anything."""
    command, rest = root, list(args)
    ctx = root.context_class(root, info_name="indexed")
    tokens: list[str] = []
    while isinstance(command, TyperGroup):
        try:
            _, remaining, _ = command.make_parser(ctx).parse_args(list(rest))
        except UsageError:
            return Route(tokens, command, ctx, rest, ok=False)
        if not remaining:
            return Route(tokens, command, ctx, [], ok=True)
        child = command.get_command(ctx, remaining[0])
        if child is None:
            return Route(tokens, command, ctx, remaining, ok=False)
        tokens.append(remaining[0])
        ctx = child.context_class(child, info_name=remaining[0], parent=ctx)
        command, rest = child, remaining[1:]
    return Route(tokens, command, ctx, rest, ok=True)


def _wants_help(args: Sequence[str]) -> bool:
    return "--help" in (args[: args.index("--")] if "--" in args else args)


def is_machine_run(root: Any, args: Sequence[str]) -> bool:
    if os.environ.get("_INDEXED_COMPLETE") or not _wants_json(root, args, os.environ):
        return False
    # Help is not a protocol, even for a command that speaks one.
    return _wants_help(args) or resolve_route(root, args).name not in _EXCLUDED


def _not_covered(root: Any, args: Sequence[str], route: Route) -> int | None:
    """Refuse a command nobody has given an envelope yet, without running it."""
    root_options = {name for name, _ in _root_options(root, args)}
    if not route.ok or root_options & {"--version", "--help"} or _wants_help(args):
        return None
    if isinstance(route.command, TyperGroup):
        # A bare group only reports usage, unless it runs on its own.
        if route.tokens and not route.command.invoke_without_command:
            return None
    if route.name in _COVERED:
        return None
    output.error(
        "usage_error",
        f"'indexed {route.name}' is not supported with --output json yet.",
        "indexed --help",
    )
    return 2


def _ensure_streams() -> None:
    """Give a closed stdout or stderr somewhere to go, so writing cannot fail."""
    for fd, name in ((1, "stdout"), (2, "stderr")):
        try:
            os.fstat(fd)
        except OSError:
            sink = os.open(os.devnull, os.O_WRONLY)
            if sink != fd:
                os.dup2(sink, fd)
                os.close(sink)
            setattr(sys, name, open(fd, "w", closefd=False))
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))


@contextmanager
def _captured_stdout() -> Generator[
    tuple[io.StringIO, Callable[[str], None]], None, None
]:
    """Keep native writers off stdout too; yield the capture and a real writer."""
    real, buffer = sys.stdout, io.StringIO()
    real.flush()
    try:
        saved = os.dup(1)
        os.dup2(2, 1)
    except OSError:
        saved = None
    sys.stdout = buffer

    def write(line: str) -> None:
        if saved is not None:
            os.dup2(saved, 1)
        try:
            real.write(line + "\n")
            real.flush()
        finally:
            if saved is not None:
                os.dup2(2, 1)

    try:
        yield buffer, write
    finally:
        sys.stdout = real
        if saved is not None:
            # Late writes through the original object must still miss stdout.
            if sys.__stdout__ is not None:
                sys.__stdout__.flush()
            os.dup2(saved, 1)
            os.close(saved)


def _usage_error(exc: UsageError, route: Route) -> None:
    if route.name == "index create" and (
        isinstance(exc, (NoArgsIsHelpError, NoSuchOption))
        or exc.message == "Missing command."
    ):
        sources = ", ".join(route.command.list_commands(route.ctx))
        output.error(
            "missing_argument",
            f"A source type is required: {sources}.",
            "indexed index create files",
        )
        return
    # The parser quotes leftover words, which for `config set` may be a secret.
    if route.name == "config set" and "extra argument" in exc.message:
        output.error(
            "usage_error",
            "Too many arguments; quote the value.",
            "indexed config set --help",
        )
        return
    hint = "indexed --help"
    if route.tokens:
        hint = f"indexed {route.name} --help"
    if isinstance(exc, NoArgsIsHelpError) or exc.message == "Missing command.":
        output.error("usage_error", "Choose a subcommand", hint)
        return
    code = "missing_argument" if isinstance(exc, MissingParameter) else "usage_error"
    output.error(code, exc.format_message(), hint)


def _invoke(
    root: Any,
    args: list[str],
    route: Route,
    click_main: Callable[..., Any],
    extra: dict[str, Any],
) -> int:
    """The command's exit code; every way out is reported, none is raised."""
    try:
        answered = _not_covered(root, args, route)
        if answered is not None:
            return answered
        result = click_main(args=list(args), standalone_mode=False, **extra)
        return result if isinstance(result, int) else 0
    except UsageError as exc:
        _usage_error(exc, route)
        return exc.exit_code
    except ClickException as exc:
        output.error("usage_error", exc.format_message())
        return exc.exit_code
    except Abort, EOFError:
        output.error("cancelled", "Aborted")
        return 1
    except KeyboardInterrupt:
        return 130
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:
        from indexed.config.errors import IndexedError

        from .errors import exit_code_for

        output.error(*output.classify(exc))
        if isinstance(exc, IndexedError):
            return exit_code_for(exc)
        # A file that is not there is a state of the store, not a defect.
        if not isinstance(exc, OSError):
            sys.stderr.write(output.clean_external(traceback.format_exc()))
        return 1


def run(
    root: Any,
    args: list[str],
    click_main: Callable[..., Any],
    *,
    standalone_mode: bool = True,
    **extra: Any,
) -> int:
    """Run ``args`` and print the envelope; exit when ``standalone_mode``."""
    started = time.perf_counter()
    _ensure_streams()
    report = output.start()
    route = Route([], root, None, [], ok=False)
    try:
        with forced_simple_output(), _captured_stdout() as (captured, write):
            try:
                route = resolve_route(root, args)
                if route.name == _STREAMING:
                    report.write = lambda: write(
                        _line(
                            _envelope(route, report, int(bool(report.errors)), started)
                        )
                    )
                code = _invoke(root, args, route, click_main, extra)
            except KeyboardInterrupt:
                code = 130
            # Before the finishers, so a half-done entry says it was cancelled.
            if code == 130 and not report.errors:
                output.error("cancelled", "Interrupted")
            for finish in report.finishers:
                finish()
        said = captured.getvalue()
        if code == 0 and report.data is None and _wants_help(args):
            report.data = {"help": said.strip()}
        elif not route.name.startswith("config"):
            # `config` text is a table of values, so it is never replayed.
            sys.stderr.write(output.clean_external(said))
        if code and not report.errors:
            _unexplained(report, route, code)
        # A watch that already printed its passes adds a line only for a failure.
        if not report.published or code or report.errors:
            document = _envelope(route, report, code, started)
            if route.name == _STREAMING:
                print(_line(document))
            else:
                print_json(document)
    finally:
        output.stop()
    if standalone_mode:
        sys.exit(code)
    return code


def _unexplained(report: output.Report, route: Route, code: int) -> None:
    """Name a failure the command reported only as text."""
    message = output.clean_external(report.said or "")
    if code == 2:
        output.error("usage_error", message or "Invalid usage.")
    elif report.said and route.name.startswith("install"):
        output.error("config_invalid", message)
    else:
        output.error("internal_error", message or "The command failed.")


def _line(document: CliEnvelope) -> str:
    return json.dumps(document, default=str, separators=(",", ":"))


def _envelope(
    route: Route, report: output.Report, code: int, started: float
) -> CliEnvelope:
    from indexed.utils.version import installed_version

    return {
        "schema": CLI_SCHEMA,
        "command": route.name,
        "ok": code == 0,
        "exit_code": code,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "version": installed_version(),
        "store": report.store,
        "data": report.data,
        "warnings": report.warnings,
        "errors": report.errors,
    }
