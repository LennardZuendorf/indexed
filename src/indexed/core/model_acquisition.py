"""Bounded, categorized acquisition of embedding models from the HuggingFace Hub.

One seam both engines share: ``core.v1``'s ``model_manager`` and ``core.v2``'s
``embedding.local`` call :func:`acquire_with_retry` so a failed download/load
becomes ONE actionable :class:`~indexed.core.errors.ModelAcquisitionError`
instead of dependency retry chatter. Pure stdlib + ``indexed.utils.retry`` —
no heavy ML import, and no v1/v2 coupling (``core.v2`` may not import
``core.v1``).

Retry contract: a transient failure (network / HTTP 429) is retried up to
``MAX_ATTEMPTS`` times with exponential backoff, so an acquisition attempt
terminates deterministically. Permanent failures (missing repo, auth/gated)
fail immediately. Every retry is logged at DEBUG, so ``--debug`` retains the
timeline while the default surface shows only the final diagnostic. Token-like
secrets are redacted from any cause text carried into a message or log.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import threading
import time
from pathlib import Path
from typing import Callable, TypeVar
from urllib.parse import urlparse

from loguru import logger

from indexed.core.errors import ModelAcquisitionError
from indexed.utils.logger import enforce_third_party_policy
from indexed.utils.onnx_embedding import graph_path
from indexed.utils.retry import is_transient_http_error

T = TypeVar("T")

#: Failure categories (drive the remedy chosen by ``ModelAcquisitionError``).
NETWORK = "network"
RATE_LIMIT = "rate_limit"
AUTH = "auth"
MISSING = "missing"
#: A local cache that is present but cannot be read/loaded (re-download needed).
CORRUPT = "corrupt"
UNKNOWN = "unknown"

#: Outcomes of :func:`fetch_onnx_export`; every caller reports one of them.
ONNX_PRESENT = "present"  # the export is in the snapshot
ONNX_FETCHED = "fetched"  # it was missing and the top-up landed it
ONNX_ABSENT = "absent"  # the repository publishes no such file
ONNX_UNREACHABLE = "unreachable"  # network/deploy failure; nothing landed
ONNX_SKIPPED = "skipped"  # offline mode, or a miss already recorded

#: The export the fast backend runs, and nothing else: a cache that already
#: holds the ~88 MB of weights must not re-fetch them to gain the graph.
ONNX_EXPORT_PATTERNS = ("onnx/model.onnx", "onnx/model.onnx_data")

#: A miss is remembered for a while, so a repository that publishes no export
#: (or a host with no route to the Hub) pays one probe per TTL instead of one
#: per search — a CLI search is a fresh process, so nothing else lasts.
ONNX_MISS_TTL_SECONDS = 6 * 60 * 60
_ONNX_MISS_MARKER = ".indexed-no-onnx"
_OFFLINE_ENV = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")

#: A bounded TCP probe of the Hub (honouring ``HF_ENDPOINT`` mirrors) before the
#: top-up: the Hub client retries a refused connection five times with backoff,
#: which measured 27 s on a dead network — a search cannot pay that for an
#: optimisation it can live without.
HUB_PROBE_TIMEOUT_SECONDS = 2.0

#: Documented retry budget for one acquisition attempt (see module docstring).
MAX_ATTEMPTS = 3
#: Exponential backoff base in seconds (1s, 2s, ... between attempts).
BASE_DELAY_SECONDS = 1.0
#: Longest redacted root-cause snippet carried into the final diagnostic.
_MAX_CAUSE_CHARS = 200

_RETRYABLE = frozenset({NETWORK, RATE_LIMIT})
_AUTH_STATUS = frozenset({401, 403})
_MISSING_NAMES = (
    "RepositoryNotFoundError",
    "EntryNotFoundError",
    "RevisionNotFoundError",
    "LocalEntryNotFoundError",
)
_SECRET_PATTERNS = (
    (re.compile(r"hf_[A-Za-z0-9]{10,}"), "hf_***"),
    (
        re.compile(
            r"(?i)\b(authorization|api[_-]?key|token|password|secret)\b"
            r"\s*[:=]\s*(?:bearer\s+)?\S+"
        ),
        r"\1=***",
    ),
    (re.compile(r"//[^/\s@]+@"), "//***@"),
)

_sleep: Callable[[float], None] = time.sleep


def redact(text: str) -> str:
    """Strip token-shaped secrets (HF tokens, auth headers, URL creds)."""
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def cause_summary(exc: BaseException) -> str:
    """A single redacted, length-capped line describing the root cause."""
    raw = str(exc).strip()
    first_line = raw.splitlines()[0] if raw else type(exc).__name__
    return redact(first_line)[:_MAX_CAUSE_CHARS]


def _status_code(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is None:
        return None
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def categorize(exc: BaseException) -> str:
    """Classify an acquisition failure into a remedy-bearing category."""
    name = type(exc).__name__
    if "GatedRepo" in name:
        return AUTH
    if any(marker in name for marker in _MISSING_NAMES):
        return MISSING
    status = _status_code(exc)
    if status == 429:
        return RATE_LIMIT
    if status in _AUTH_STATUS:
        return AUTH
    if status == 404:
        return MISSING
    if is_transient_http_error(exc):
        return NETWORK
    return UNKNOWN


def is_retryable(category: str) -> bool:
    """True when the category is worth another attempt within the budget."""
    return category in _RETRYABLE


def _retry_after_seconds(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    try:
        value = headers.get("Retry-After")
    except Exception:  # noqa: BLE001 - a malformed header must not mask the error
        return None
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def acquisition_error(
    exc: BaseException,
    *,
    model_name: str,
    action: str,
    cache_dir: object,
    cache_state: str,
    attempts: int,
) -> ModelAcquisitionError:
    """Build the single actionable error for a failed acquisition attempt."""
    return ModelAcquisitionError(
        model_name,
        action=action,
        category=categorize(exc),
        cache_dir=cache_dir,
        cache_state=cache_state,
        attempts=attempts,
        cause=cause_summary(exc),
    )


def local_load_error(
    exc: BaseException,
    *,
    model_name: str,
    cache_dir: object,
    cache_state: str,
) -> ModelAcquisitionError:
    """A cached-but-unloadable model: re-download, never blame the network.

    Used when the cache predicate said "cached" and the offline load still
    failed — that is a corrupt/incomplete local snapshot, not a connectivity
    problem, so it must not get a "check your network" remedy.
    """
    return ModelAcquisitionError(
        model_name,
        action="load",
        category=CORRUPT,
        cache_dir=cache_dir,
        cache_state=cache_state,
        attempts=1,
        cause=cause_summary(exc),
    )


# The top-up outcome is a user-facing line, so it goes through this module's
# stdlib logger (the channel the CLI and `caplog` already see) while the retry
# timeline above stays on loguru at DEBUG.
_log = logging.getLogger(__name__)


def _offline_declared() -> bool:
    return any(
        os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}
        for name in _OFFLINE_ENV
    )


def _hub_reachable() -> bool:
    """A bounded TCP connect to the Hub endpoint (``HF_ENDPOINT`` aware).

    The deadline covers DNS *and* the connect: ``create_connection`` applies its
    timeout per resolved address and resolves without one, so a slow resolver or
    several dropped attempts can exceed the budget on their own. The probe runs
    in a daemon thread and is abandoned at the deadline — it holds no lock and
    the process is about to choose a backend, not to wait.
    """
    endpoint = os.environ.get("HF_ENDPOINT") or "https://huggingface.co"
    parsed = urlparse(endpoint if "//" in endpoint else f"https://{endpoint}")
    host = parsed.hostname or "huggingface.co"
    port = parsed.port or (443 if parsed.scheme != "http" else 80)
    reached: list[bool] = []

    def probe() -> None:
        try:
            with socket.create_connection(
                (host, port), timeout=HUB_PROBE_TIMEOUT_SECONDS
            ):
                reached.append(True)
        except OSError:
            reached.append(False)

    worker = threading.Thread(target=probe, name="hub-probe", daemon=True)
    worker.start()
    worker.join(HUB_PROBE_TIMEOUT_SECONDS)
    return bool(reached and reached[0])


def _miss_recorded(root: Path) -> bool:
    try:
        age = time.time() - (root / _ONNX_MISS_MARKER).stat().st_mtime
    except OSError:
        return False
    return age < ONNX_MISS_TTL_SECONDS


def _record_miss(root: Path) -> None:
    try:
        (root / _ONNX_MISS_MARKER).touch()
    except OSError:
        pass  # a read-only cache cannot be stamped; the probe just repeats


def _clear_miss(root: Path) -> None:
    try:
        (root / _ONNX_MISS_MARKER).unlink(missing_ok=True)
    except OSError:
        pass


def fetch_onnx_export(
    snapshot: str | Path,
    *,
    model_name: str,
    repo_id: str,
    force: bool = False,
    repair: bool = False,
) -> str:
    """Fetch ONLY the ONNX export into an already-cached snapshot.

    The export is what makes a CLI search fast (no ``import
    sentence_transformers``), so a cache that predates it — or one a torch-only
    download left behind — must heal without re-acquiring the whole ~178 MB set
    ``indexed init --force`` would: one ``snapshot_download`` restricted to
    ``ONNX_EXPORT_PATTERNS``, one attempt behind a bounded reachability probe (a
    search must not sit through a retry budget), and never an exception. An
    unreachable Hub leaves the torch backend working and says so at INFO.

    A miss — no such file in the repository, or no route to it — is stamped next
    to the snapshot so the next process does not pay the probe again (a CLI
    search is a fresh process, so nothing in memory lasts); see
    ``ONNX_MISS_TTL_SECONDS``. Offline mode is never stamped: that is the user's
    declaration, not the repository's answer. ``force`` ignores a recorded miss —
    ``indexed init`` is the explicit repair command and must be able to retry
    now, while the implicit search path waits out the TTL. ``repair`` re-fetches
    even when the graph is on disk, for the one case a local check cannot see:
    an interrupted export that left ``model.onnx`` without its
    ``model.onnx_data`` sidecar, which only a failed load reveals.

    Returns one of the ``ONNX_*`` outcome constants for the caller to report.
    """
    root = Path(snapshot)
    if graph_path(root).is_file() and not repair:
        return ONNX_PRESENT
    if _offline_declared():
        _log.info(
            "Not fetching the ONNX export for '%s': offline mode is set.", model_name
        )
        return ONNX_SKIPPED
    if not force and not repair and _miss_recorded(root):
        return ONNX_SKIPPED
    if not force and not repair and not _hub_reachable():
        # The implicit path bounds its own cost; an explicit repair
        # (``indexed init``, ``force=True``) dials the Hub and lets the client
        # report, exactly as the full download path already does.
        _record_miss(root)
        _log.info(
            "Could not fetch the ONNX export for '%s' (Hub unreachable); the "
            "torch backend stays in service.",
            model_name,
        )
        return ONNX_UNREACHABLE

    try:
        from huggingface_hub import snapshot_download

        # The import reconfigures HF's own logger; re-assert the policy or its
        # notice prints twice (#211), same as every other Hub call site.
        enforce_third_party_policy("huggingface_hub")

        # Pinned to the cached revision: an unpinned call would fetch `main`'s
        # export into a NEW snapshot and move `refs/main` there, where the
        # weights the cache predicate needs are missing (a full re-download at
        # the next search). Pinned, the file lands in the snapshot we load.
        snapshot_download(
            repo_id=repo_id,
            allow_patterns=list(ONNX_EXPORT_PATTERNS),
            revision=root.name,
        )
    except Exception as exc:  # noqa: BLE001 - a top-up may never break a load
        _record_miss(root)
        _log.info(
            "Could not fetch the ONNX export for '%s' (%s); the torch backend "
            "stays in service.",
            model_name,
            cause_summary(exc),
        )
        return ONNX_UNREACHABLE

    if not graph_path(root).is_file():
        _record_miss(root)
        _log.info(
            "Repository '%s' publishes no ONNX export (%s).",
            repo_id,
            ", ".join(ONNX_EXPORT_PATTERNS),
        )
        return ONNX_ABSENT

    _clear_miss(root)
    _log.info(
        "Fetched the ONNX export for '%s' (%s); searches no longer pay the "
        "torch import.",
        model_name,
        ", ".join(ONNX_EXPORT_PATTERNS),
    )
    return ONNX_FETCHED


def acquire_with_retry(
    func: Callable[[], T],
    *,
    model_name: str,
    action: str,
    cache_dir: object,
    cache_state: Callable[[], str],
    attempts: int = MAX_ATTEMPTS,
    base_delay: float = BASE_DELAY_SECONDS,
    sleep: Callable[[float], None] | None = None,
) -> T:
    """Run ``func`` with a bounded retry, raising one actionable error.

    ``func`` is the whole acquisition step (a hub download or a model load).
    Transient failures are retried up to ``attempts`` times; a missing repo or
    an auth/gated failure raises immediately. When the budget is exhausted the
    last failure is wrapped in ``ModelAcquisitionError`` naming the model, its
    cache state, and a category-specific remedy. ``cache_state`` is a callable
    because the state can change across attempts (a partial download).
    """
    budget = max(1, attempts)
    do_sleep = sleep if sleep is not None else _sleep
    attempt = 0
    while True:
        attempt += 1
        try:
            return func()
        except Exception as exc:  # noqa: BLE001 - re-raised typed below
            category = categorize(exc)
            if not is_retryable(category) or attempt >= budget:
                raise acquisition_error(
                    exc,
                    model_name=model_name,
                    action=action,
                    cache_dir=cache_dir,
                    cache_state=cache_state(),
                    attempts=attempt,
                ) from exc
            delay = base_delay * (2 ** (attempt - 1))
            retry_after = _retry_after_seconds(exc)
            if retry_after is not None:
                delay = max(delay, retry_after)
            logger.debug(
                "Model acquisition attempt {}/{} for '{}' failed ({}): {}; "
                "retrying in {:.1f}s",
                attempt,
                budget,
                model_name,
                category,
                cause_summary(exc),
                delay,
            )
            do_sleep(delay)


__all__ = [
    "AUTH",
    "BASE_DELAY_SECONDS",
    "CORRUPT",
    "MAX_ATTEMPTS",
    "MISSING",
    "NETWORK",
    "ONNX_ABSENT",
    "ONNX_EXPORT_PATTERNS",
    "ONNX_FETCHED",
    "ONNX_MISS_TTL_SECONDS",
    "ONNX_PRESENT",
    "ONNX_SKIPPED",
    "ONNX_UNREACHABLE",
    "RATE_LIMIT",
    "UNKNOWN",
    "acquisition_error",
    "acquire_with_retry",
    "categorize",
    "cause_summary",
    "fetch_onnx_export",
    "is_retryable",
    "local_load_error",
    "redact",
]
