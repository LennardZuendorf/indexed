"""Strict reads: a reader raises where it would otherwise drop content.

For an update nobody watches, where publishing a partial read loses data.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit, urlunsplit

_STRICT: ContextVar[bool] = ContextVar("indexed_strict_reads", default=False)


class IncompleteReadError(RuntimeError):
    """A source could not be read completely under strict reads."""


@contextmanager
def strict_reads() -> Generator[None, None, None]:
    """Turn strict reads on; asyncio tasks started inside inherit it."""
    token = _STRICT.set(True)
    try:
        yield
    finally:
        _STRICT.reset(token)


def strict_reads_enabled() -> bool:
    return _STRICT.get()


def _status_of(cause: BaseException | None) -> int | None:
    status = getattr(cause, "status_code", None)
    if status is None:
        status = getattr(getattr(cause, "response", None), "status_code", None)
    return status


def describe_failure(cause: BaseException) -> str:
    """Name a failure without quoting it: its text can hold a signed URL."""
    if isinstance(cause, IncompleteReadError):
        return str(cause)  # written by this module
    status = _status_of(cause)
    return f"HTTP {status}" if status else type(cause).__name__


def bare_url(url: str) -> str:
    """``url`` without its user info, query and fragment, safe to report."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<malformed URL>"
    host = parts.netloc.rpartition("@")[2]
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def fail_if_strict(message: str, cause: BaseException | None = None) -> None:
    """Raise :class:`IncompleteReadError` when strict reads are on.

    The cause is not chained, so a printed traceback cannot quote it either.
    """
    if _STRICT.get():
        detail = f": {describe_failure(cause)}" if cause else ""
        raise IncompleteReadError(f"{message}{detail}") from None


# Besides a network failure (no status) and any 5xx: what may work next time.
_RETRYABLE_STATUS = frozenset({401, 408, 429})


def fail_if_transient(
    message: str, *, status: int | None = None, cause: BaseException | None = None
) -> None:
    """:func:`fail_if_strict` for a download that may succeed next time.

    A lasting refusal (403, 404, ...) returns, so one unreadable file cannot
    block its source for ever. A failure without a status (timeout, connection,
    anything unexpected) counts as transient.
    """
    if status is None:
        status = _status_of(cause)
    if status is None or status >= 500 or status in _RETRYABLE_STATUS:
        fail_if_strict(message if cause else f"{message}: HTTP {status}", cause)
