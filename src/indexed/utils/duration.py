"""Refresh intervals written as ``30m``, ``6h`` or ``1d``."""

import re

#: A shorter pace would spend a source's API quota for nothing.
MIN_INTERVAL_SECONDS = 300

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_INTERVAL = re.compile(r"([0-9]{1,9})([smhd])")


def parse_interval(text: str) -> float:
    """Seconds of ``text``; ``ValueError`` when malformed or under five minutes."""
    match = _INTERVAL.fullmatch(text.strip().lower())
    if match is None:
        raise ValueError("write an interval like '30m', '6h' or '1d'")
    seconds = int(match[1]) * _UNITS[match[2]]
    if seconds < MIN_INTERVAL_SECONDS:
        raise ValueError("a refresh interval must be at least five minutes ('5m')")
    return float(seconds)
