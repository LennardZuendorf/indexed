"""Retry policy for registry and embed requests."""

from __future__ import annotations

import random
import threading
import time


class RetryBudget:
    """Attempts one process may spend, shared by every worker thread."""

    def __init__(self, attempts: int = 5) -> None:
        self.attempts = attempts
        self._lock = threading.Lock()

    def spend(self) -> bool:
        """Charge one attempt; False when the budget is exhausted."""
        with self._lock:
            if self.attempts <= 0:
                return False
            self.attempts -= 1
            return True


def with_retry(call, *, budget: RetryBudget, base_delay: float = 0.5):
    """Call ``call`` with exponential backoff and full jitter.

    429 and 503 are transient and retried; 401 and 404 are permanent and raise
    immediately, because retrying an auth or missing-resource failure only
    delays the honest answer.
    """
    delay = base_delay
    while True:
        try:
            return call()
        except TransientError as exc:
            if not budget.spend():
                raise
            time.sleep(random.uniform(0, delay))
            delay = min(delay * 2, 30.0)
            if exc.retry_after is not None:
                time.sleep(exc.retry_after)


class TransientError(RuntimeError):
    """A request worth retrying; ``retry_after`` mirrors the response header."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after
