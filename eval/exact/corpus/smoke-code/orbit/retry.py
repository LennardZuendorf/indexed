"""Retry accounting for orbit.retry."""

class RetryBudget:
    """Spend one unit for each failure and stop when exhausted."""

    def consume(self):
        self.remaining -= 1
        return self.remaining > 0
