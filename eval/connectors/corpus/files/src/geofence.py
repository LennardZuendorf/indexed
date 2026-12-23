"""Detect when a courier van reaches a stop."""

from math import asin, cos, radians, sin, sqrt

ARRIVAL_RADIUS_M = 80


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two positions (haversine)."""
    dlat, dlon = radians(lat2 - lat1), radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return 2 * 6_371_000 * asin(sqrt(a))


def has_arrived(positions: list, stop) -> bool:
    """Require three readings in a row inside the radius, so GPS jumps are ignored."""
    recent = positions[-3:]
    return len(recent) == 3 and all(
        distance_m(p.lat, p.lon, stop.lat, stop.lon) <= ARRIVAL_RADIUS_M for p in recent
    )
