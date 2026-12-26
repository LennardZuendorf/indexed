import re
import time

from loguru import logger

#: ``user:password@`` in a URL; every masker replaces it with ``//***@``.
URL_USERINFO = re.compile(r"//[^/\s'\"]*@")
#: Credentials a request URL or its error text can carry.
_URL_SECRETS = (
    (URL_USERINFO, "//***@"),
    (
        re.compile(r"(?i)([?&](?:\w*token|\w*key|password|secret|sig)=)[^&\s'\"]+"),
        r"\1***",
    ),
)


def _redact(text: str) -> str:
    for pattern, replacement in _URL_SECRETS:
        text = pattern.sub(replacement, text)
    return text


TRANSIENT_HTTP_STATUS: frozenset[int] = frozenset({429, 500, 502, 503, 504, 529})


def is_transient_http_error(exc: BaseException) -> bool:
    """Return True if exc represents a transient HTTP or network failure."""
    status = getattr(exc, "status_code", None)
    if status is None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    if status is not None:
        return int(status) in TRANSIENT_HTTP_STATUS
    return isinstance(exc, (ConnectionError, TimeoutError, OSError))


def _retry_after(exc: BaseException) -> float:
    """Return the seconds a 429/529 response asks to wait, else 0."""
    try:
        status = getattr(exc, "status_code", None) or getattr(
            getattr(exc, "response", None), "status_code", None
        )
        if status not in (429, 529):
            return 0.0
        headers = getattr(getattr(exc, "response", None), "headers", {}) or {}
        return float(headers.get("Retry-After") or 0)
    except Exception:
        return 0.0


def execute_with_retry(func, func_identifier, retries=3, delay=1, max_delay=None):
    """Execute function with simple retry and basic backoff.

    - Retries only on transient HTTP errors (429, 5xx incl. 529) or network failures
    - Re-raises permanent HTTP errors (401, 404, etc.) immediately
    - Exponential backoff: delay * (2 ** attempt)
    - If exception exposes HTTP status 429/529 and a Retry-After header, honor it
    - ``max_delay`` caps each wait; a longer Retry-After gives up at once
    """
    for attempt in range(retries):
        try:
            return func()
        except Exception as e:
            if not is_transient_http_error(e):
                raise

            logger.warning(
                _redact(
                    f'Attempt of "{func_identifier}" number {attempt + 1} failed: {e}'
                )
            )
            if attempt < retries - 1:
                sleep_time = delay * (2**attempt)
                # Try to respect rate limiting if present
                retry_after = _retry_after(e)
                if max_delay is not None:
                    if retry_after > max_delay:
                        raise
                    sleep_time = min(sleep_time, max_delay)
                    retry_after = min(retry_after, max_delay)
                sleep_time = max(retry_after, sleep_time)
                time.sleep(sleep_time)
            else:
                logger.error(f"All {retries} attempts failed.")
                raise e
