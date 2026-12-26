"""``--output json``; added keys keep the schema number, breaking changes bump it."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

CLI_SCHEMA = "indexed.cli/1"

ErrorCode = Literal[
    "usage_error",
    "missing_argument",
    "confirmation_required",
    "collection_not_found",
    "collection_unavailable",
    "config_invalid",
    "storage_error",
    "source_failed",
    "internal_error",
    "cancelled",
]


class CliWarning(TypedDict):
    code: str
    message: str


class CliError(TypedDict):
    code: ErrorCode
    message: str
    hint: str | None
    """A command or a variable name that helps, when there is one."""


class CliStore(TypedDict):
    mode: str
    path: str
    definition: str | None
    """The ``indexed.toml`` that scoped the command, when one did."""


class CliEnvelope(TypedDict):
    schema: str
    command: str
    """The canonical route (``index search``), whichever alias was typed."""

    ok: bool
    exit_code: int
    elapsed_ms: int
    version: str
    store: CliStore | None
    data: dict[str, Any] | None
    warnings: list[CliWarning]
    errors: list[CliError]


__all__ = [
    "CLI_SCHEMA",
    "CliEnvelope",
    "CliError",
    "CliStore",
    "CliWarning",
    "ErrorCode",
]
