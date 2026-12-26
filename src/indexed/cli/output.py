"""What a command reports into the ``indexed.cli/1`` envelope; silent without it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, NoReturn
from urllib.parse import urlsplit

import typer

from indexed.protocols.cli_output import CliError, CliStore, CliWarning, ErrorCode

from .utils.masking import clean, clean_external
from .utils.simple_output import print_json


@dataclass
class Report:
    """The envelope parts a running command has filled in so far."""

    data: dict[str, Any] | None = None
    store: CliStore | None = None
    warnings: list[CliWarning] = field(default_factory=list)
    errors: list[CliError] = field(default_factory=list)
    #: The last error a command printed, for an exit that named no code.
    said: str | None = None
    #: Run before the document is built, to settle half-filled parts.
    finishers: list[Callable[[], None]] = field(default_factory=list)
    #: Writes this report as one line now (``index watch``).
    write: Callable[[], None] | None = None
    published: int = 0


_report: Report | None = None


def start() -> Report:
    global _report
    _report = Report()
    return _report


def stop() -> None:
    global _report
    _report = None


def active() -> bool:
    return _report is not None


def set_data(data: dict[str, Any]) -> None:
    if _report is not None:
        _report.data = data


def emit(payload: dict[str, Any]) -> None:
    """A command's JSON payload: the envelope's ``data``, or printed as before."""
    if _report is None:
        print_json(payload)
    else:
        _report.data = payload


def warn(code: str, message: str) -> None:
    if _report is None:
        return
    warning: CliWarning = {"code": code, "message": clean(message)}
    if warning not in _report.warnings:
        _report.warnings.append(warning)


def error(code: ErrorCode, message: str, hint: str | None = None) -> None:
    if _report is not None:
        _report.errors.append({"code": code, "message": clean(message), "hint": hint})


def note(message: str) -> None:
    if _report is not None:
        _report.said = message


def said() -> str | None:
    return _report.said if _report is not None else None


def errors() -> list[CliError]:
    return _report.errors if _report is not None else []


def on_finish(finisher: Callable[[], None]) -> None:
    if _report is not None:
        _report.finishers.append(finisher)


def data() -> dict[str, Any]:
    """The data being filled in; an empty one is started on first use."""
    if _report is None:
        return {}
    if _report.data is None:
        _report.data = {}
    return _report.data


def publish_pass() -> None:
    """Print what one pass reported as its own line, and start afresh."""
    if _report is None or _report.write is None:
        return
    _report.write()
    _report.published += 1
    _report.data = {"collections": []}
    # Settled entries are dropped, so a long watch does not retain every pass.
    _report.warnings, _report.errors, _report.finishers = [], [], []
    _report.said = None


def require_collection_name(name: str | None) -> None:
    """A path is not a collection: say so before anything opens it."""
    if _report is None or name is None:
        return
    from indexed.config.collection_names import is_valid_collection_name

    if not is_valid_collection_name(name):
        fail_collection(name)


def require_usable_name(name: str) -> None:
    """A name a command would create or read history for is a usage matter."""
    if _report is None:
        return
    from indexed.config.collection_names import is_valid_collection_name

    if not is_valid_collection_name(name):
        fail("usage_error", f"Invalid collection name {name!r}.")


def fail(
    code: ErrorCode, message: str, hint: str | None = None, *, exit_code: int = 1
) -> NoReturn:
    error(code, message, hint)
    raise typer.Exit(exit_code)


def fail_collection(name: str, *, unreadable: bool = False) -> NoReturn:
    """The two ways a named collection cannot be used."""
    code: ErrorCode = "collection_not_found"
    state = "not found"
    if unreadable:
        code, state = "collection_unavailable", "is corrupt or unreadable"
    fail(code, f"Collection '{name}' {state}", "indexed index inspect")


def refuse(
    code: ErrorCode,
    message: str,
    hint: str | None = None,
    *,
    printed: str | None = None,
    exit_code: int = 1,
) -> NoReturn:
    """:func:`fail` for a refusal that is also printed as text, in every mode."""
    from .utils.components import print_error

    error(code, message, hint)
    print_error(printed or message)
    raise typer.Exit(exit_code)


def one_collection(positional: str | None, option: str | None) -> str | None:
    """The collection from the positional argument or ``--collection``."""
    if option is None:
        return positional
    if positional and positional != option:
        refuse(
            "usage_error",
            "Pass the collection once.",
            printed="Pass the collection once — as a positional OR --collection, "
            "not both.",
        )
    return option


def set_store(cli_ctx: Any, *, include_unresolved: bool = True) -> None:
    """Name the store a command resolved, with the resolver's own notices."""
    if _report is None:
        return
    selection = getattr(cli_ctx, "selection", None)
    _report.store = {
        # A workspace definition always reads the global store.
        "mode": "global" if selection is not None else str(cli_ctx.mode),
        "path": str(cli_ctx.collections_path),
        "definition": str(selection.path) if selection is not None else None,
    }
    for notice in getattr(cli_ctx, "warnings", ()):
        warn("store_notice", str(notice))
    for entry in getattr(selection, "unresolved", ()) if include_unresolved else ():
        warn("collection_unavailable", str(entry.reason))


_MISSING_SOURCE = re.compile(r"Path does not exist: (.+?)(?= \[type=|\n|$)")


def _remote_failure(exc: BaseException) -> str | None:
    """A short message when ``exc`` is, or wraps, a failed call to a remote source."""
    for error in (exc, exc.__cause__):
        module = type(error).__module__
        api = module.startswith("indexed.connectors.") and type(
            error
        ).__name__.endswith(("APIError", "GraphQLError"))
        if not api and module.split(".")[0] not in ("requests", "httpx"):
            continue
        url = getattr(error, "url", None)
        status = getattr(error, "status_code", None) or getattr(
            getattr(error, "response", None), "status_code", None
        )
        try:
            request = getattr(error, "request", None)
        except RuntimeError:  # httpx raises when no request was attached
            request = None
        host = urlsplit(str(url or getattr(request, "url", ""))).hostname
        if status:
            reason = f"HTTP {status}"
        elif api:
            reason = str(error).partition("\n")[0]
            reason = clean_external(re.sub(r"\?\S*?(?=:?\s|:?$)", "", reason))
        else:
            reason = "could not connect"
        where = f" at {host}" if host else ""
        return f"Source request failed{where}: {reason}"[:200]
    return None


def classify(exc: BaseException) -> tuple[ErrorCode, str, str | None]:
    """``(code, message, hint)`` for an exception that ended a command."""
    # A source with nothing to read reaches us wrapped in several exception types.
    text = str(exc)
    if missing := _MISSING_SOURCE.search(text):
        message = f"Source path does not exist: {missing[1]}"
        return "source_failed", clean_external(message), None
    if "No documents found for collection" in text:
        return "source_failed", clean_external(text.splitlines()[0]), None
    from indexed.config.errors import (
        ConfigurationError,
        IndexedError,
        StorageError,
        WorkspaceSelectionError,
    )
    from indexed.core import errors as core

    from .errors import format_cli_error

    # Ahead of OSError: requests' errors are OSErrors.
    if not isinstance(exc, IndexedError) or isinstance(exc, core.CoreV2Error):
        if remote := _remote_failure(exc):
            return "source_failed", remote, None
    if isinstance(exc, OSError):
        return "storage_error", clean_external(f"{type(exc).__name__}: {exc}"), None
    if not isinstance(exc, IndexedError):
        name = type(exc).__name__
        if name == "TOMLDecodeError":
            return "config_invalid", clean_external(str(exc)), "indexed config validate"
        # A raw validation error echoes the rejected input, which may be a secret.
        detail = "" if name == "ValidationError" else clean_external(str(exc))
        return "internal_error", f"{name}: {detail}" if detail else name, None

    message = clean_external(format_cli_error(exc))
    if isinstance(exc, WorkspaceSelectionError):
        return "config_invalid", message, "INDEXED_WORKSPACE"
    if isinstance(exc, ConfigurationError):
        return "config_invalid", message, "indexed config validate"
    if isinstance(exc, StorageError):
        return "storage_error", message, None
    if isinstance(exc, core.UnsafeDeletionError):
        return "confirmation_required", message, "--allow-deletions"
    if isinstance(exc, core.StaleReferenceError):
        if exc.reason == "collection-missing":
            return "collection_not_found", message, "indexed index inspect"
        if exc.reason == "collection-unusable":
            return "collection_unavailable", message, "indexed index inspect"
        return "usage_error", message, "indexed index search"
    if isinstance(exc, (core.EmptyQueryError, core.InvalidReferenceError)):
        return "usage_error", message, "indexed index search"
    if isinstance(exc, core.ModelAcquisitionError):
        return "source_failed", message, "indexed init"
    if isinstance(
        exc,
        (
            core.LegacyCollectionError,
            core.CollectionRecoveryError,
            core.UnknownEngineVersionError,
            core.UnknownVectorStoreError,
        ),
    ):
        return "collection_unavailable", message, "indexed index inspect"
    return "internal_error", message, None


def fail_exception(exc: BaseException, *, exit_code: int | None = None) -> NoReturn:
    """Report a caught error, keeping the exit code the command gives it today."""
    from .errors import exit_code_for

    if exit_code is None:
        from indexed.config.errors import IndexedError

        exit_code = exit_code_for(exc) if isinstance(exc, IndexedError) else 1
    fail(*classify(exc), exit_code=exit_code)
